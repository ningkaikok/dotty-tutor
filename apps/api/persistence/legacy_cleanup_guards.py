"""Shared source-row lock protocol for reversible legacy-content cleanup."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from persistence.database import decode_json
from persistence.legacy_textbook_cleanup_store import legacy_textbook_cleanup_manifests
from persistence.schema import chapter_records, upload_jobs

_TOMBSTONE_FIELDS = {
    "chapterId": "chapterIds", "chapter_id": "chapterIds", "chapterIds": "chapterIds", "chapter_ids": "chapterIds",
    "lessonId": "lessonIds", "lesson_id": "lessonIds", "lessonIds": "lessonIds", "lesson_ids": "lessonIds",
    "batchId": "batchIds", "batch_id": "batchIds", "batchIds": "batchIds", "batch_ids": "batchIds",
    "questionId": "questionIds", "question_id": "questionIds", "questionIds": "questionIds", "question_ids": "questionIds",
}
_CHAPTER_ID_KEYS = {"chapterId", "chapter_id", "chapterIds", "chapter_ids"}


def active_cleanup_snapshot(connection: Connection, upload_id: str) -> dict[str, Any] | None:
    row = connection.execute(select(legacy_textbook_cleanup_manifests.c.snapshot_json).where(
        legacy_textbook_cleanup_manifests.c.upload_id == upload_id,
        legacy_textbook_cleanup_manifests.c.status == "applied",
    )).mappings().first()
    value = decode_json(row["snapshot_json"]) if row else None
    return value if isinstance(value, dict) else None


def active_cleanup_snapshots(connection: Connection) -> list[dict[str, Any]]:
    rows = connection.execute(select(legacy_textbook_cleanup_manifests.c.snapshot_json).where(
        legacy_textbook_cleanup_manifests.c.status == "applied",
    )).mappings().all()
    return [v for row in rows if isinstance((v := decode_json(row["snapshot_json"])), dict)]


def lock_upload_for_legacy_write(connection: Connection, upload_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    row = connection.execute(select(upload_jobs.c.status).where(
        upload_jobs.c.upload_id == upload_id,
    ).with_for_update(read=True)).mappings().first()
    if not row:
        return {}, None
    if row["status"] in {"deleted", "deleting"}:
        raise ValueError("教材来源不可用于生成派生产物")
    return dict(row), active_cleanup_snapshot(connection, upload_id)


def tombstoned_ids(marker: dict[str, Any] | None, key: str) -> set[str]:
    values = marker.get(key, []) if marker else []
    return {str(v) for v in values} if isinstance(values, list) else set()


def legacy_job_is_tombstoned(connection: Connection, upload_id: str, job_id: str) -> bool:
    return job_id in tombstoned_ids(active_cleanup_snapshot(connection, upload_id), "jobIds")


def exact_id_is_tombstoned(connection: Connection, identifier: str, key: str) -> bool:
    return any(identifier in tombstoned_ids(s, key) for s in active_cleanup_snapshots(connection))


def job_is_tombstoned(connection: Connection, job_id: str) -> bool:
    return exact_id_is_tombstoned(connection, job_id, "jobIds")


def tombstoned_job_ids(connection: Connection) -> set[str]:
    """Load all tombstoned job IDs once per query batch to avoid N+1 manifest scans."""
    retired: set[str] = set()
    for snapshot in active_cleanup_snapshots(connection):
        retired.update(tombstoned_ids(snapshot, "jobIds"))
    return retired


def payload_targets_tombstoned_output(payload: dict[str, Any], marker: dict[str, Any] | None) -> bool:
    def visit(value: Any) -> bool:
        if isinstance(value, dict):
            for k, child in value.items():
                if (target := _TOMBSTONE_FIELDS.get(str(k))) and (retired := tombstoned_ids(marker, target)):
                    items = child if isinstance(child, list) else [child]
                    if any(str(i) in retired for i in items):
                        return True
                if isinstance(child, (dict, list)) and visit(child):
                    return True
        elif isinstance(value, list):
            return any(visit(c) for c in value if isinstance(c, (dict, list)))
        return False

    return visit(payload)


def payload_targets_any_tombstoned_output(connection: Connection, payload: dict[str, Any]) -> bool:
    return any(payload_targets_tombstoned_output(payload, m) for m in active_cleanup_snapshots(connection))


def source_upload_id_for_payload(connection: Connection, payload: dict[str, Any]) -> str | None:
    chapter_ids: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for k, child in value.items():
                if k in _CHAPTER_ID_KEYS:
                    items = child if isinstance(child, list) else [child]
                    chapter_ids.update(i for i in items if isinstance(i, str))
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for c in value:
                if isinstance(c, (dict, list)):
                    visit(c)

    visit(payload)
    if not chapter_ids:
        return None
    rows = connection.execute(select(chapter_records.c.chapter_json).where(
        chapter_records.c.chapter_id.in_(chapter_ids),
    )).mappings().all()
    for row in rows:
        chapter = decode_json(row["chapter_json"])
        revisions = chapter.get("sourceRevisions", []) if isinstance(chapter, dict) else []
        for rev in reversed(revisions) if isinstance(revisions, list) else ():
            if isinstance(rev, dict) and rev.get("uploadId"):
                return str(rev["uploadId"])
    return None
