"""Persistence operations for textbook uploads and generated questions."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, update

from persistence.base import DatabaseStore
from persistence.database import decode_json, row_to_camel
from persistence.legacy_cleanup_guards import (
    active_cleanup_snapshot,
    active_cleanup_snapshots,
    exact_id_is_tombstoned,
    lock_upload_for_legacy_write,
    tombstoned_ids,
)
from persistence.schema import (
    batch_questions,
    question_revisions,
    run_snapshots,
    upload_jobs,
)


class TextbookStore(DatabaseStore):
    """Store import jobs, question batches and recoverable library records."""

    @staticmethod
    def _filter_retired_result(
        value: Any, *, batch_ids: set[str], question_ids: set[str], field: str | None = None,
    ) -> Any:
        def retired(payload: Any) -> bool:
            if not isinstance(payload, dict):
                return False
            question = payload.get("question")
            qid = question.get("id") if isinstance(question, dict) else payload.get("questionId")
            if qid is not None and str(qid) in question_ids:
                return True
            bid = payload.get("batchId") or payload.get("batch_id")
            return bid is not None and str(bid) in batch_ids

        if field in {"questionPayload", "firstBatchJson"} and retired(value):
            return None
        if field in {"questionPayloads", "questions"} and isinstance(value, list):
            return [item for item in value if not retired(item)]
        if field in {"batchPayloads", "batchGuideCards", "batchCurrentRevisionIds", "batchQuestionKeys"} and isinstance(value, dict):
            return {
                str(k): (
                    child if field != "batchPayloads"
                    else TextbookStore._filter_retired_result(child, batch_ids=batch_ids, question_ids=question_ids)
                )
                for k, child in value.items()
                if str(k) not in batch_ids and not (field == "batchPayloads" and retired(child))
            }
        if isinstance(value, dict):
            return {k: TextbookStore._filter_retired_result(c, batch_ids=batch_ids, question_ids=question_ids, field=str(k)) for k, c in value.items()}
        if isinstance(value, list):
            return [TextbookStore._filter_retired_result(c, batch_ids=batch_ids, question_ids=question_ids) for c in value]
        return value

    def _resolve_upload_directory(self, stored_directory: str, upload_id: str) -> Path:
        root = self.root.resolve()
        if stored_directory.startswith("@data/"):
            directory = (self.root / stored_directory.removeprefix("@data/")).resolve(strict=False)
        else:
            directory = Path(stored_directory).expanduser().resolve(strict=False)
        try:
            directory.relative_to(root)
            return directory
        except ValueError:
            return (self.upload_root / upload_id).resolve(strict=False)

    def _upsert_batch_question(
        self, connection: Any, *, upload_id: str, batch_id: str, payload: dict[str, Any],
        guide_cards: list[dict[str, Any]], created_at: float, current_revision_id: str | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "upload_id": upload_id, "batch_id": batch_id, "question_id": payload["question"]["id"],
            "payload_json": payload, "guide_cards_json": guide_cards, "created_at": created_at,
        }
        update_cols = ["question_id", "payload_json", "guide_cards_json", "created_at"]
        if current_revision_id is not None:
            values["current_revision_id"] = current_revision_id
            update_cols.append("current_revision_id")
        self._upsert(connection, batch_questions, values, ["upload_id", "batch_id"], update_cols)

    @staticmethod
    def _insert_question_revision(
        connection: Any, *, upload_id: str, source_question_key: str, operation: str,
        payload: dict[str, Any], guide_cards: list[dict[str, Any]], run_id: str,
        revision_source: str, revision_id: str | None = None,
    ) -> dict[str, Any]:
        revision_id = revision_id or uuid.uuid4().hex
        created_at = time.time()
        previous = connection.execute(
            select(question_revisions.c.revision_id, question_revisions.c.revision_number)
            .where(
                question_revisions.c.upload_id == upload_id,
                question_revisions.c.source_question_key == source_question_key,
            )
            .order_by(question_revisions.c.revision_number.desc()).limit(1)
        ).mappings().first()
        number = int(previous["revision_number"] + 1) if previous else 1
        prev_id = previous["revision_id"] if previous else None
        connection.execute(question_revisions.insert().values(
            revision_id=revision_id, upload_id=upload_id, source_question_key=source_question_key,
            revision_number=number, operation=operation, previous_revision_id=prev_id,
            payload_json=payload, guide_cards_json=guide_cards, run_id=run_id,
            created_at=created_at, revision_source=revision_source,
        ))
        return {
            "revisionId": revision_id, "uploadId": upload_id, "sourceQuestionKey": source_question_key,
            "revisionNumber": number, "operation": operation, "previousRevisionId": prev_id,
            "runId": run_id, "createdAt": created_at, "revisionSource": revision_source,
        }

    def save_job(self, job: dict[str, Any]) -> None:
        result = job.get("result")
        import_id = result.get("importId") if isinstance(result, dict) else job.get("importId")
        now = time.time()
        directory = Path(job["directory"]).expanduser().resolve(strict=False)
        try:
            relative_directory = directory.relative_to(self.root.resolve()).as_posix()
        except ValueError:
            relative_directory = f"uploads/{job['uploadId']}"
        values = {
            "upload_id": job["uploadId"], "import_id": import_id, "filename": job["filename"],
            "content_type": job["contentType"], "size": job["size"], "chunk_size": job["chunkSize"],
            "total_chunks": job["totalChunks"], "source_text": job.get("sourceText", ""),
            "directory": f"@data/{relative_directory}", "status": job["status"],
            "progress": job.get("progress", 0), "message": job.get("message", ""),
            "result_json": result, "started_at": job.get("startedAt", now),
            "updated_at": job.get("updatedAt", now), "completed_at": job.get("completedAt"),
        }
        with self.engine.begin() as connection:
            if connection.execute(select(upload_jobs.c.status).where(
                upload_jobs.c.upload_id == job["uploadId"],
            ).with_for_update()).scalar_one_or_none() == "deleted":
                return
            self._upsert(
                connection, upload_jobs, values, ["upload_id"],
                [k for k in values if k not in {"upload_id", "started_at"}],
            )

    def load_job(self, upload_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(upload_jobs).where(upload_jobs.c.upload_id == upload_id)).mappings().first()
            if not row:
                return None
            question_rows = connection.execute(
                select(
                    batch_questions.c.batch_id, batch_questions.c.payload_json,
                    batch_questions.c.guide_cards_json, batch_questions.c.current_revision_id,
                ).where(batch_questions.c.upload_id == upload_id)
                .order_by(batch_questions.c.created_at, batch_questions.c.batch_id)
            ).mappings().all()
            marker = active_cleanup_snapshot(connection, upload_id)
        retired_batches, retired_questions = tombstoned_ids(marker, "batchIds"), tombstoned_ids(marker, "questionIds")
        result = decode_json(row["result_json"]) if row["result_json"] is not None else None
        if result is not None and marker:
            result = self._filter_retired_result(result, batch_ids=retired_batches, question_ids=retired_questions)
        visible_rows = []
        for item in question_rows:
            payload = decode_json(item["payload_json"])
            qid = (payload.get("question") or {}).get("id") if isinstance(payload, dict) else None
            if item["batch_id"] in retired_batches or (qid is not None and str(qid) in retired_questions):
                continue
            visible_rows.append(item)
        return {
            **row_to_camel(row, omit=("result_json", "directory")),
            "directory": self._resolve_upload_directory(str(row["directory"] or ""), str(row["upload_id"])),
            "result": result,
            "batchPayloads": {item["batch_id"]: decode_json(item["payload_json"]) for item in visible_rows},
            "batchGuideCards": {item["batch_id"]: decode_json(item["guide_cards_json"]) for item in visible_rows},
            "batchCurrentRevisionIds": {item["batch_id"]: item["current_revision_id"] for item in visible_rows},
            "batchQuestionKeys": (result or {}).get("batchQuestionKeys", {}),
            "processingBatches": set(),
        }

    def save_question(
        self, upload_id: str, batch_id: str, payload: dict[str, Any], guide_cards: list[dict[str, Any]] | None = None,
    ) -> None:
        self.save_questions(upload_id, [(batch_id, payload, guide_cards or [])])

    def save_questions(
        self, upload_id: str, questions: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    ) -> None:
        now = time.time()
        with self.engine.begin() as connection:
            _, marker = lock_upload_for_legacy_write(connection, upload_id)
            for batch_id, payload, guide_cards in questions:
                if (batch_id in tombstoned_ids(marker, "batchIds")
                        or str(payload["question"]["id"]) in tombstoned_ids(marker, "questionIds")):
                    raise ValueError("该历史题目已撤回，不能由旧任务重新写入")
                self._upsert_batch_question(
                    connection, upload_id=upload_id, batch_id=batch_id,
                    payload=payload, guide_cards=guide_cards, created_at=now,
                )

    def list_imports(self) -> list[dict[str, Any]]:
        from domain.chapters.material import classify_material

        with self.engine.connect() as connection:
            rows = connection.execute(
                select(
                    upload_jobs.c.upload_id, upload_jobs.c.import_id, upload_jobs.c.filename,
                    upload_jobs.c.size, upload_jobs.c.status, upload_jobs.c.result_json,
                    upload_jobs.c.source_text, upload_jobs.c.started_at, upload_jobs.c.updated_at,
                ).where(upload_jobs.c.status == "complete", upload_jobs.c.result_json.is_not(None))
                .order_by(upload_jobs.c.updated_at.desc())
            ).mappings().all()
            cleaned_uploads = {m["uploadId"] for m in active_cleanup_snapshots(connection)}
        items = []
        for row in rows:
            result = decode_json(row["result_json"])
            if not isinstance(result, dict):
                continue
            extraction = result.get("extraction", {})
            question_count = extraction.get("questionCount", 0)
            if row["upload_id"] in cleaned_uploads:
                visible = self.load_job(row["upload_id"]) or {}
                visible_result = visible.get("result") or {}
                payloads = [*(visible.get("batchPayloads") or {}).values(), *(visible_result.get("questionPayloads") or [])]
                if visible_result.get("questionPayload"):
                    payloads.append(visible_result["questionPayload"])
                question_count = len({
                    p["question"]["id"] for p in payloads
                    if isinstance(p, dict) and isinstance(p.get("question"), dict) and p["question"].get("id")
                })
            kind = result.get("materialKind", "unknown")
            if kind == "unknown":
                kind = classify_material(row["filename"], row["source_text"] or "")["kind"]
            items.append({
                "uploadId": row["upload_id"], "importId": row["import_id"], "filename": row["filename"],
                "size": row["size"], "status": row["status"], "questionCount": question_count,
                "materialKind": kind, "pageCount": extraction.get("pageCount"),
                "chapter": extraction.get("chapter", "教材练习"), "updatedAt": row["updated_at"],
            })
        return items

    def find_completed_import(self, import_id: str, *, exclude_upload_id: str | None = None) -> dict[str, Any] | None:
        if not import_id:
            return None
        conds = [upload_jobs.c.import_id == import_id, upload_jobs.c.status == "complete"]
        if exclude_upload_id:
            conds.append(upload_jobs.c.upload_id != exclude_upload_id)
        with self.engine.connect() as connection:
            row = connection.execute(
                select(upload_jobs.c.upload_id, upload_jobs.c.filename).where(*conds)
                .order_by(upload_jobs.c.updated_at.asc()).limit(1)
            ).mappings().first()
        return {"uploadId": row["upload_id"], "filename": row["filename"]} if row else None

    def soft_delete_import(self, upload_id: str) -> bool:
        with self.engine.begin() as connection:
            result = connection.execute(upload_jobs.update().where(
                upload_jobs.c.upload_id == upload_id, upload_jobs.c.status != "deleted",
            ).values(status="deleted", updated_at=time.time()))
        return result.rowcount > 0

    def create_run_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        values = {
            "run_id": snapshot["runId"], "operation": snapshot["operation"], "scope": snapshot["scope"],
            "target_upload_id": snapshot.get("targetUploadId"), "target_question_key": snapshot.get("targetQuestionKey"),
            "target_publication_id": snapshot.get("targetPublicationId"), "status": "running",
            "config_json": snapshot.get("config") or {}, "started_at": snapshot.get("startedAt", time.time()),
        }
        with self.engine.begin() as connection:
            if upload_id := values["target_upload_id"]:
                _, marker = lock_upload_for_legacy_write(connection, str(upload_id))
                if values["target_question_key"] and str(values["target_question_key"]) in tombstoned_ids(marker, "batchIds"):
                    raise ValueError("该历史题目已撤回，不能继续创建运行快照")
                if snapshot["runId"] in tombstoned_ids(marker, "runSnapshotIds"):
                    raise ValueError("该历史运行快照已撤回，不能重新使用")
            connection.execute(run_snapshots.insert().values(**values))
        return self.get_run_snapshot(snapshot["runId"])  # type: ignore[return-value]

    def finish_run_snapshot(
        self, run_id: str, *, status: str, result: dict[str, Any] | None = None, error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if status not in {"succeeded", "failed"}:
            raise ValueError("运行只能从 running 结束为 succeeded 或 failed")
        with self.engine.begin() as connection:
            preview = connection.execute(select(run_snapshots.c.target_upload_id).where(run_snapshots.c.run_id == run_id)).mappings().first()
            if preview and preview["target_upload_id"]:
                _, marker = lock_upload_for_legacy_write(connection, str(preview["target_upload_id"]))
                if run_id in tombstoned_ids(marker, "runSnapshotIds"):
                    raise ValueError("该历史运行快照已撤回，不能继续写入")
            changed = connection.execute(update(run_snapshots).where(
                run_snapshots.c.run_id == run_id, run_snapshots.c.status == "running",
            ).values(status=status, result_json=result, error_json=error, completed_at=time.time()))
        if changed.rowcount != 1:
            raise ValueError("运行不存在，或已经结束；不可再次修改运行快照")
        return self.get_run_snapshot(run_id)  # type: ignore[return-value]

    def get_run_snapshot(self, run_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(run_snapshots).where(run_snapshots.c.run_id == run_id)).mappings().first()
            if not row:
                return None
            marker = active_cleanup_snapshot(connection, str(row["target_upload_id"])) if row["target_upload_id"] else None
            if run_id in tombstoned_ids(marker, "runSnapshotIds") or exact_id_is_tombstoned(connection, run_id, "runSnapshotIds"):
                return None
        return row_to_camel(row, json_cols=("config_json", "result_json", "error_json"))

    def list_run_snapshots(self, *, upload_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        query = select(run_snapshots.c.run_id).order_by(run_snapshots.c.started_at.desc()).limit(min(limit, 200))
        if upload_id:
            query = query.where(run_snapshots.c.target_upload_id == upload_id)
        with self.engine.connect() as connection:
            ids = list(connection.execute(query).scalars().all())
        return [s for rid in ids if (s := self.get_run_snapshot(rid)) is not None]

    def append_question_revision(
        self, *, upload_id: str, source_question_key: str, operation: str, payload: dict[str, Any],
        guide_cards: list[dict[str, Any]], run_id: str, revision_source: str = "model_generated",
    ) -> dict[str, Any]:
        revision_id = uuid.uuid4().hex
        with self.engine.begin() as connection:
            _, marker = lock_upload_for_legacy_write(connection, upload_id)
            if (source_question_key in tombstoned_ids(marker, "batchIds")
                    or revision_id in tombstoned_ids(marker, "questionRevisionIds")):
                raise ValueError("该历史题目已撤回，不能新增修订")
            return self._insert_question_revision(
                connection, upload_id=upload_id, source_question_key=source_question_key, operation=operation,
                payload=payload, guide_cards=guide_cards, run_id=run_id, revision_source=revision_source,
                revision_id=revision_id,
            )

    def append_revision_and_save_question(
        self, *, upload_id: str, source_question_key: str, operation: str, payload: dict[str, Any],
        guide_cards: list[dict[str, Any]], run_id: str, revision_source: str = "model_generated",
    ) -> dict[str, Any]:
        return self.append_revisions_and_save_questions(
            upload_id=upload_id, questions=[(source_question_key, payload, guide_cards)],
            operation=operation, run_id=run_id, revision_source=revision_source,
        )[0]

    def append_revisions_and_save_questions(
        self, *, upload_id: str, questions: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
        operation: str, run_id: str, replace_keys: list[str] | None = None,
        revision_source: str = "model_generated",
    ) -> list[dict[str, Any]]:
        if not questions:
            return []
        for _, payload, _ in questions:
            payload["question"]["id"]
        revisions: list[dict[str, Any]] = []
        with self.engine.begin() as connection:
            _, marker = lock_upload_for_legacy_write(connection, upload_id)
            batch_ids, question_ids = tombstoned_ids(marker, "batchIds"), tombstoned_ids(marker, "questionIds")
            if any(key in batch_ids for key in (replace_keys or [])):
                raise ValueError("该历史题目批次已撤回，不能由旧任务重新写入")
            if any(k in batch_ids or str(p["question"]["id"]) in question_ids for k, p, _ in questions):
                raise ValueError("该历史题目已撤回，不能由旧任务重新写入")
            if replace_keys:
                connection.execute(delete(batch_questions).where(
                    batch_questions.c.upload_id == upload_id, batch_questions.c.batch_id.in_(replace_keys),
                ))
            for key, payload, guide_cards in questions:
                rev = self._insert_question_revision(
                    connection, upload_id=upload_id, source_question_key=key, operation=operation,
                    payload=payload, guide_cards=guide_cards, run_id=run_id, revision_source=revision_source,
                )
                self._upsert_batch_question(
                    connection, upload_id=upload_id, batch_id=key, payload=payload,
                    guide_cards=guide_cards, created_at=rev["createdAt"], current_revision_id=rev["revisionId"],
                )
                revisions.append(rev)
        return revisions

    def list_question_revisions(self, upload_id: str, source_question_key: str) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            marker = active_cleanup_snapshot(connection, upload_id)
            if source_question_key in tombstoned_ids(marker, "batchIds"):
                return []
            retired = tombstoned_ids(marker, "questionRevisionIds")
            rows = connection.execute(select(question_revisions).where(
                question_revisions.c.upload_id == upload_id,
                question_revisions.c.source_question_key == source_question_key,
            ).order_by(question_revisions.c.revision_number)).mappings().all()
        return [
            row_to_camel(row, json_cols=("payload_json", "guide_cards_json"))
            for row in rows if str(row["revision_id"]) not in retired
        ]

    def get_current_question_revision_id(self, upload_id: str, source_question_key: str) -> str | None:
        with self.engine.connect() as connection:
            marker = active_cleanup_snapshot(connection, upload_id)
            if source_question_key in tombstoned_ids(marker, "batchIds"):
                return None
            return connection.execute(select(batch_questions.c.current_revision_id).where(
                batch_questions.c.upload_id == upload_id, batch_questions.c.batch_id == source_question_key,
            )).scalar_one_or_none()

    def activate_question_revision(self, *, upload_id: str, source_question_key: str, revision_id: str) -> dict[str, Any]:
        with self.engine.begin() as connection:
            _, marker = lock_upload_for_legacy_write(connection, upload_id)
            if (source_question_key in tombstoned_ids(marker, "batchIds")
                    or revision_id in tombstoned_ids(marker, "questionRevisionIds")):
                raise ValueError("该历史题目或修订已撤回，不能恢复")
            target = connection.execute(select(question_revisions).where(
                question_revisions.c.revision_id == revision_id,
                question_revisions.c.upload_id == upload_id,
                question_revisions.c.source_question_key == source_question_key,
            )).mappings().first()
            if not target:
                raise LookupError("这条历史修订不存在，或不属于这道题")
            payload, guide_cards = decode_json(target["payload_json"]), decode_json(target["guide_cards_json"])
            self._upsert_batch_question(
                connection, upload_id=upload_id, batch_id=source_question_key, payload=payload,
                guide_cards=guide_cards, created_at=time.time(), current_revision_id=target["revision_id"],
            )
        return row_to_camel(target, json_cols=("payload_json", "guide_cards_json"))
