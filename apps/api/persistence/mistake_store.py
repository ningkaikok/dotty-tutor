"""Persistence for the mistake-coach domain."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from domain.constants import DEMO_LEARNER_ID
from domain.questions.pipeline import replace_question_prompt
from persistence.database import row_to_camel

mistake_metadata = MetaData()
json_document = JSON().with_variant(JSONB(), "postgresql")

mistake_items = Table(
    "mistake_items",
    mistake_metadata,
    Column("mistake_id", String(64), primary_key=True),
    Column("learner_id", String(128), nullable=False),
    Column("source_filename", Text, nullable=False),
    Column("content_type", String(255), nullable=False),
    Column("source_image_path", Text, nullable=False),
    Column("source_image_url", Text, nullable=False),
    Column("question_payload_json", json_document, nullable=False),
    Column("guide_cards_json", json_document, nullable=False, default=list),
    Column("ocr_run_json", json_document, nullable=False, default=dict),
    Column("model_run_json", json_document, nullable=False, default=dict),
    Column("original_answer", Text, nullable=False, default=""),
    Column("subject", String(80), nullable=False, default="数学"),
    Column("grade_band", String(80), nullable=False, default="初中"),
    Column("chapter", Text, nullable=False),
    Column("knowledge_point", Text, nullable=False),
    Column("error_reason", String(32)),
    Column("ai_error_reason", String(32)),
    Column("ai_error_reason_confidence", Float),
    Column("notes", Text, nullable=False, default=""),
    Column("status", String(32), nullable=False, default="pending_confirmation"),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
    Column("confirmed_at", Float),
)

mistake_attributions = Table(
    "mistake_attributions",
    mistake_metadata,
    Column("attribution_id", String(64), primary_key=True),
    Column("mistake_id", String(64), ForeignKey("mistake_items.mistake_id", ondelete="CASCADE"), nullable=False),
    Column("source", String(16), nullable=False),
    Column("category", String(32), nullable=False),
    Column("confidence", Float, nullable=False),
    Column("evidence_json", json_document, nullable=False, default=dict),
    Column("model_version", String(96)),
    Column("created_at", Float, nullable=False),
    Column("accepted_at", Float),
    CheckConstraint("source IN ('self', 'ai', 'teacher')", name="ck_mistake_attributions_source"),
    CheckConstraint("category <> ''", name="ck_mistake_attributions_category"),
    CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_mistake_attributions_confidence"),
)

Index("idx_mistake_items_learner", mistake_items.c.learner_id, mistake_items.c.updated_at.desc())
Index("idx_mistake_items_status", mistake_items.c.learner_id, mistake_items.c.status)
Index("idx_mistake_attributions_mistake_created", mistake_attributions.c.mistake_id, mistake_attributions.c.created_at.desc(), mistake_attributions.c.attribution_id)
Index("idx_mistake_attributions_source_category", mistake_attributions.c.source, mistake_attributions.c.category, mistake_attributions.c.created_at.desc())


def _valid_mistake_id(value: str) -> bool:
    return bool(value) and value not in {".", ".."} and not any(sep in value for sep in ("/", "\\", "\x00"))


class MistakeStore:
    def __init__(
        self, *, engine: Engine | None = None, database_url: str | None = None,
        data_root: str | Path, file_assets: Any | None = None,
    ) -> None:
        if engine is None:
            if not database_url:
                raise ValueError("engine 或 database_url 必须提供一个")
            self.engine = create_engine(database_url, future=True)
        else:
            self.engine = engine
        self.root = Path(data_root).expanduser().resolve()
        self.mistake_root = self.root / "mistakes"
        self.mistake_root.mkdir(parents=True, exist_ok=True)
        self.file_assets = file_assets

    def _validate_confined_path(self, candidate: Path, mistake_id: str) -> tuple[Path, Path]:
        """Validate candidate is inside mistake_root/mistake_id with no symlinks."""
        if not _valid_mistake_id(mistake_id):
            raise ValueError("错题标识无效")
        if self.mistake_root.is_symlink():
            raise ValueError("错题数据根目录不能是符号链接")
        root_abs = Path(os.path.abspath(self.mistake_root))
        cand_abs = Path(os.path.abspath(candidate.expanduser()))
        try:
            relative = cand_abs.relative_to(root_abs)
        except ValueError as error:
            raise ValueError("错题原图必须位于当前实例的错题数据目录内") from error
        if not relative.parts or relative.parts[0] != mistake_id or any(p in {".", ".."} for p in relative.parts):
            raise ValueError("错题原图与错题身份不匹配")
        current = self.mistake_root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("错题原图路径不能包含符号链接")
        resolved = cand_abs.resolve(strict=False)
        try:
            resolved.relative_to(self.mistake_root.resolve())
        except ValueError as error:
            raise ValueError("错题目录超出受管目录") from error
        return relative, resolved

    def item_directory(self, mistake_id: str) -> Path:
        if not _valid_mistake_id(mistake_id):
            raise ValueError("错题标识无效")
        if self.mistake_root.is_symlink():
            raise ValueError("错题数据根目录不能是符号链接")
        directory = self.mistake_root / mistake_id
        if directory.is_symlink():
            raise ValueError("错题目录不能是符号链接")
        directory.mkdir(parents=True, exist_ok=True)
        try:
            directory.resolve().relative_to(self.mistake_root.resolve())
        except ValueError as error:
            raise ValueError("错题目录超出受管目录") from error
        return directory

    def _stored_source_path(self, value: str, mistake_id: str) -> str:
        if not value:
            return ""
        candidate = Path(value).expanduser()
        if ".." in candidate.parts:
            raise ValueError("错题原图路径不能包含父目录跳转")
        if not candidate.is_absolute():
            candidate = self.root / candidate
        relative, _ = self._validate_confined_path(candidate, mistake_id)
        return f"mistakes/{relative.as_posix()}"

    def _current_source_path(self, stored_path: str, mistake_id: str) -> str:
        if not stored_path or not _valid_mistake_id(mistake_id) or "\x00" in stored_path:
            return ""
        candidate = Path(stored_path).expanduser()
        if ".." in candidate.parts:
            return ""
        if candidate.is_absolute():
            parts = candidate.parts
            anchors = [i for i, p in enumerate(parts) if p == "mistakes"]
            relative_parts = parts[anchors[-1] + 1:] if anchors else ()
        else:
            raw = tuple(p for p in stored_path.replace("\\", "/").split("/") if p)
            relative_parts = raw[1:] if raw and raw[0] == "mistakes" else ()
        if not relative_parts:
            return ""
        try:
            _, resolved = self._validate_confined_path(self.mistake_root.joinpath(*relative_parts), mistake_id)
        except ValueError:
            return ""
        return str(resolved)

    def _safe_local_path(self, path: Path, mistake_id: str) -> Path | None:
        try:
            self._validate_confined_path(path, mistake_id)
        except ValueError:
            return None
        return Path(os.path.abspath(path.expanduser()))

    def persist_capture_files(self, learner_id: str, mistake_id: str, directory: Path) -> int:
        _, resolved = self._validate_confined_path(directory, mistake_id)
        files: list[Path] = []
        for path in sorted(resolved.rglob("*")):
            if path.is_symlink():
                raise ValueError("错题文件目录中出现符号链接")
            current = resolved
            for part in path.relative_to(resolved).parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError("错题文件目录中出现符号链接")
            if path.is_file() and not path.name.endswith((".partial", ".part")):
                files.append(path)
        if self.file_assets is None or not getattr(self.file_assets, "enabled", False):
            return 0
        for path in files:
            self.file_assets.persist_mistake_file(learner_id, mistake_id, path)
        return len(files)

    def create(self, item: dict[str, Any]) -> dict[str, Any]:
        with self.engine.begin() as connection:
            connection.execute(mistake_items.insert().values(
                mistake_id=item["mistakeId"], learner_id=item.get("learnerId", DEMO_LEARNER_ID),
                source_filename=item["sourceFilename"], content_type=item["contentType"],
                source_image_path=self._stored_source_path(str(item.get("sourceImagePath") or ""), str(item["mistakeId"])),
                source_image_url=item["sourceImageUrl"], question_payload_json=item["questionPayload"],
                guide_cards_json=item.get("guideCards", []), ocr_run_json=item.get("ocrRun", {}),
                model_run_json=item.get("modelRun", {}), original_answer=item.get("originalAnswer", ""),
                subject=item.get("subject", "数学"), grade_band=item.get("gradeBand", "初中"),
                chapter=item["chapter"], knowledge_point=item["knowledgePoint"],
                error_reason=item.get("errorReason"), ai_error_reason=item.get("aiErrorReason"),
                ai_error_reason_confidence=item.get("aiErrorReasonConfidence"), notes=item.get("notes", ""),
                status=item.get("status", "pending_confirmation"), created_at=item["createdAt"],
                updated_at=item["updatedAt"], confirmed_at=item.get("confirmedAt"),
            ))
        return self.get(item["mistakeId"]) or item

    def create_capture(self, item: dict[str, Any]) -> dict[str, Any]:
        return self.create_capture_with_status(item)[0]

    def create_capture_with_status(self, item: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        try:
            return self.create(item), True
        except IntegrityError:
            if (existing := self.get(item["mistakeId"])) is not None:
                return existing, False
            raise

    def delete_capture(self, mistake_id: str, *, source_image_path: str) -> bool:
        portable_path = self._stored_source_path(source_image_path, mistake_id)
        with self.engine.begin() as connection:
            result = connection.execute(delete(mistake_items).where(
                mistake_items.c.mistake_id == mistake_id,
                mistake_items.c.source_image_path == portable_path,
                mistake_items.c.status == "pending_confirmation",
            ))
        return bool(result.rowcount)

    def record_published_attempt(
        self, *, learner_id: str, publication: dict[str, Any], lesson: dict[str, Any],
        response: dict[str, Any], recorded_at: float | None = None,
    ) -> dict[str, Any]:
        timestamp = recorded_at or time.time()
        payload = lesson.get("questionPayload") or {}
        question = payload.get("question") or {}
        question_id = str(question.get("id") or lesson.get("lessonId") or "unknown")
        identity = f"{learner_id}:{publication['publicationId']}:{question_id}".encode("utf-8")
        mistake_id = f"paper-{hashlib.sha256(identity).hexdigest()[:32]}"
        answer_text = str(response.get("text") or "")
        values = {
            "mistake_id": mistake_id, "learner_id": learner_id,
            "source_filename": publication.get("title") or "互动试卷",
            "content_type": "application/vnd.dotty.publication+json",
            "source_image_path": "", "source_image_url": "", "question_payload_json": payload,
            "guide_cards_json": lesson.get("guideCards") or [],
            "ocr_run_json": payload.get("ocrRun") or {}, "model_run_json": payload.get("modelRun") or {},
            "original_answer": answer_text, "subject": "数学", "grade_band": "初中",
            "chapter": str(question.get("chapter") or "未归类章节"),
            "knowledge_point": str(question.get("knowledgePoint") or "未归类知识点"),
            "error_reason": None, "notes": "由互动试卷答错后自动记录", "status": "unmastered",
            "created_at": timestamp, "updated_at": timestamp, "confirmed_at": None,
        }
        update_keys = ("question_payload_json", "guide_cards_json", "model_run_json", "original_answer",
                       "chapter", "knowledge_point", "status", "updated_at")
        with self.engine.begin() as connection:
            connection.execute(postgresql_insert(mistake_items).values(**values).on_conflict_do_update(
                index_elements=[mistake_items.c.mistake_id], set_={k: values[k] for k in update_keys},
            ))
        return self.get(mistake_id) or {"mistakeId": mistake_id, **values}

    def activate_published_attempt(self, mistake_id: str, learner_id: str) -> dict[str, Any] | None:
        current = self.get(mistake_id)
        if not current or current.get("learnerId") != learner_id or current.get("contentType") != "application/vnd.dotty.publication+json":
            return None
        if current.get("status") != "pending_confirmation":
            return current
        with self.engine.begin() as connection:
            connection.execute(mistake_items.update().where(
                mistake_items.c.mistake_id == mistake_id, mistake_items.c.learner_id == learner_id,
                mistake_items.c.content_type == "application/vnd.dotty.publication+json",
                mistake_items.c.status == "pending_confirmation",
            ).values(status="unmastered", updated_at=time.time()))
        return self.get(mistake_id)

    def get(self, mistake_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(mistake_items).where(mistake_items.c.mistake_id == mistake_id)).mappings().first()
        return self._serialize(row) if row else None

    def _insert_attribution(self, connection: Any, **values: Any) -> None:
        connection.execute(postgresql_insert(mistake_attributions).values(**values).on_conflict_do_nothing(
            index_elements=[mistake_attributions.c.attribution_id],
        ))

    def update_ai_error_reason(
        self, mistake_id: str, *, category: str, confidence: float, updated_at: float | None = None,
        evidence: dict[str, Any] | None = None, model_version: str | None = None,
    ) -> dict[str, Any] | None:
        current = self.get(mistake_id)
        if not current or category == "unknown":
            return current
        timestamp = updated_at or time.time()
        with self.engine.begin() as connection:
            connection.execute(mistake_items.update().where(mistake_items.c.mistake_id == mistake_id).values(
                ai_error_reason=category, ai_error_reason_confidence=confidence, updated_at=timestamp,
            ))
            self._insert_attribution(
                connection,
                attribution_id=hashlib.sha256(f"ai:{mistake_id}:{category}:{timestamp}".encode("utf-8")).hexdigest(),
                mistake_id=mistake_id, source="ai", category=category, confidence=max(0.0, min(1.0, confidence)),
                evidence_json=evidence or {"source": "tutoring"}, model_version=model_version,
                created_at=timestamp, accepted_at=timestamp,
            )
        return self.get(mistake_id)

    def list(self, learner_id: str, *, include_archived: bool = False) -> list[dict[str, Any]]:
        query = select(mistake_items).where(mistake_items.c.learner_id == learner_id)
        if not include_archived:
            query = query.where(mistake_items.c.status != "archived")
        with self.engine.connect() as connection:
            rows = connection.execute(query.order_by(mistake_items.c.updated_at.desc())).mappings().all()
        return [self._serialize(row) for row in rows]

    def confirm(self, mistake_id: str, confirmation: dict[str, Any], *, confirmed_at: float | None = None) -> dict[str, Any] | None:
        current = self.get(mistake_id)
        if not current:
            return None
        timestamp = confirmed_at or time.time()
        payload = current["questionPayload"]
        question = payload["question"]
        replace_question_prompt(question, confirmation["prompt"])
        question["chapter"], question["knowledgePoint"] = confirmation["chapter"], confirmation["knowledgePoint"]
        new_self = confirmation.get("errorReason")
        error_reason = new_self if new_self is not None else current.get("errorReason")
        with self.engine.begin() as connection:
            connection.execute(mistake_items.update().where(mistake_items.c.mistake_id == mistake_id).values(
                question_payload_json=payload, original_answer=confirmation.get("originalAnswer", ""),
                subject=confirmation.get("subject", "数学"), grade_band=confirmation.get("gradeBand", "初中"),
                chapter=confirmation["chapter"], knowledge_point=confirmation["knowledgePoint"],
                error_reason=error_reason, notes=confirmation.get("notes", ""), status="unmastered",
                updated_at=timestamp, confirmed_at=timestamp,
            ))
            if new_self:
                self._insert_attribution(
                    connection,
                    attribution_id=hashlib.sha256(f"self:{mistake_id}:{new_self}:{timestamp}".encode("utf-8")).hexdigest(),
                    mistake_id=mistake_id, source="self", category=new_self, confidence=1.0,
                    evidence_json={"source": "student-confirmation"}, model_version=None,
                    created_at=timestamp, accepted_at=timestamp,
                )
        return self.get(mistake_id)

    def list_attributions(self, mistake_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(mistake_attributions).where(
                mistake_attributions.c.mistake_id == mistake_id,
            ).order_by(mistake_attributions.c.created_at, mistake_attributions.c.attribution_id)).mappings().all()
        return [self._serialize_attribution(row) for row in rows]

    def latest_attribution(self, mistake_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(mistake_attributions).where(
                mistake_attributions.c.mistake_id == mistake_id,
                mistake_attributions.c.accepted_at.is_not(None),
            ).order_by(
                mistake_attributions.c.accepted_at.desc(),
                mistake_attributions.c.created_at.desc(),
                mistake_attributions.c.attribution_id.desc(),
            ).limit(1)).mappings().first()
        return self._serialize_attribution(row) if row else None

    def set_archived(self, mistake_id: str, archived: bool) -> dict[str, Any] | None:
        current = self.get(mistake_id)
        if not current:
            return None
        trusted = current.get("contentType") == "application/vnd.dotty.publication+json"
        next_status = "archived" if archived else ("unmastered" if trusted or current["confirmedAt"] else "pending_confirmation")
        with self.engine.begin() as connection:
            connection.execute(mistake_items.update().where(
                mistake_items.c.mistake_id == mistake_id,
            ).values(status=next_status, updated_at=time.time()))
        return self.get(mistake_id)

    def mark_mastered(self, mistake_id: str) -> dict[str, Any] | None:
        current = self.get(mistake_id)
        if not current:
            return None
        if current["status"] == "mastered":
            return current
        if current["status"] != "unmastered":
            return None
        with self.engine.begin() as connection:
            connection.execute(mistake_items.update().where(
                mistake_items.c.mistake_id == mistake_id, mistake_items.c.status == "unmastered",
            ).values(status="mastered", updated_at=time.time()))
        return self.get(mistake_id)

    def _restore_file(self, learner_id: str, mistake_id: str, path: Path) -> Path | None:
        safe = self._safe_local_path(path, mistake_id)
        if safe is None:
            return None
        if self.file_assets is not None and getattr(self.file_assets, "enabled", False):
            try:
                self.file_assets.restore_mistake_file(learner_id, mistake_id, safe)
            except FileNotFoundError:
                return None
        return safe if safe.is_file() and not safe.is_symlink() else None

    def source_path(self, mistake_id: str) -> Path | None:
        item = self.get(mistake_id)
        stored = str(item.get("sourceImagePath") or "") if item else ""
        return self._restore_file(str(item["learnerId"]), mistake_id, Path(stored)) if item and stored else None

    def asset_path(self, mistake_id: str, filename: str) -> Path | None:
        if not filename or Path(filename).name != filename or "\\" in filename:
            return None
        item, source = self.get(mistake_id), self.source_path(mistake_id)
        if not item or not source:
            return None
        return self._restore_file(str(item["learnerId"]), mistake_id, source.parent / "assets" / filename)

    def _serialize(self, row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("question_payload_json", "guide_cards_json", "ocr_run_json", "model_run_json"))
        result["sourceImagePath"] = self._current_source_path(str(row["source_image_path"] or ""), str(row["mistake_id"]))
        return result

    @staticmethod
    def _serialize_attribution(row: Any) -> dict[str, Any]:
        return row_to_camel(row, json_cols=("evidence_json",))

    def close(self) -> None:
        self.engine.dispose()
