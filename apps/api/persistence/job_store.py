"""Durable storage for generic background work."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from persistence.base import DatabaseStore
from persistence.database import decode_json, row_to_camel
from persistence.legacy_cleanup_guards import (
    job_is_tombstoned,
    lock_upload_for_legacy_write,
    payload_targets_any_tombstoned_output,
    source_upload_id_for_payload,
    tombstoned_ids,
    tombstoned_job_ids,
)
from persistence.schema import background_jobs

JOB_STATUSES = {"queued", "running", "succeeded", "failed", "cancelled"}


class JobStore(DatabaseStore):
    """保存后台任务，并在数据库层约束租约和状态迁移。"""

    def _row_to_job(self, row: Any) -> dict[str, Any]:
        result = row_to_camel(row, json_cols=("payload_json", "last_error_json", "result_json"))
        result["cancelRequested"] = bool(result["cancelRequested"])
        result["progress"] = int(result["progress"] or 0)
        result["message"] = result["message"] or ""
        return result

    @staticmethod
    def _lease_conditions(
        job_id: str,
        worker_id: str,
        *,
        expected_attempt_count: int | None = None,
        live_at: float | None = None,
        not_cancelled: bool = False,
    ) -> list[Any]:
        conds: list[Any] = [
            background_jobs.c.job_id == job_id,
            background_jobs.c.status == "running",
            background_jobs.c.lease_owner == worker_id,
        ]
        if live_at is not None:
            conds.append(background_jobs.c.lease_expires_at > live_at)
        if not_cancelled:
            conds.append(background_jobs.c.cancel_requested.is_(False))
        if expected_attempt_count is not None:
            conds.append(background_jobs.c.attempt_count == expected_attempt_count)
        return conds

    def _validate_existing_job(
        self, connection: Connection, existing: Any, marker: dict[str, Any] | None,
        job_type: str, payload: dict[str, Any], reject_payload_mismatch: bool,
    ) -> dict[str, Any]:
        if str(existing["job_id"]) in tombstoned_ids(marker, "jobIds") or job_is_tombstoned(connection, str(existing["job_id"])):
            raise ValueError("该历史任务已撤回，不能重新使用")
        if reject_payload_mismatch and (existing["job_type"] != job_type or decode_json(existing["payload_json"]) != payload):
            raise ValueError("幂等键已用于不同任务请求")
        return self._row_to_job(existing)

    def create_job(
        self, job_type: str, payload: dict[str, Any], *, idempotency_key: str | None = None,
        max_attempts: int = 3, job_id: str | None = None, now: float | None = None,
        connection: Connection | None = None, reject_payload_mismatch: bool = False,
    ) -> dict[str, Any]:
        if not job_type or not job_type.strip():
            raise ValueError("job_type 不能为空")
        if max_attempts < 1:
            raise ValueError("max_attempts 必须大于 0")
        timestamp = time.time() if now is None else now
        if connection is None:
            with self.engine.begin() as active:
                result = self.create_job(
                    job_type, payload, idempotency_key=idempotency_key, max_attempts=max_attempts,
                    job_id=job_id, now=timestamp, connection=active, reject_payload_mismatch=reject_payload_mismatch,
                )
            return self.get_job(result["jobId"]) or result

        values = {
            "job_id": job_id or uuid.uuid4().hex, "job_type": job_type, "idempotency_key": idempotency_key,
            "payload_json": payload, "status": "queued", "max_attempts": max_attempts, "attempt_count": 0,
            "cancel_requested": False, "created_at": timestamp, "updated_at": timestamp,
            "progress": 0, "message": "等待 Worker 处理",
        }
        upload_id = payload.get("uploadId") or source_upload_id_for_payload(connection, payload)
        marker = lock_upload_for_legacy_write(connection, str(upload_id))[1] if upload_id else None
        if payload_targets_any_tombstoned_output(connection, payload):
            raise ValueError("该历史内容已撤回，不能为旧对象创建生成任务")
        if values["job_id"] in tombstoned_ids(marker, "jobIds") or job_is_tombstoned(connection, values["job_id"]):
            raise ValueError("该历史任务已撤回，不能重新使用")

        if idempotency_key:
            existing = connection.execute(select(background_jobs).where(
                background_jobs.c.idempotency_key == idempotency_key,
            ).with_for_update()).mappings().first()
            if existing:
                return self._validate_existing_job(connection, existing, marker, job_type, payload, reject_payload_mismatch)

        statement = postgresql_insert(background_jobs).values(**values)
        if idempotency_key:
            statement = statement.on_conflict_do_nothing(index_elements=[background_jobs.c.idempotency_key])
        if (inserted := connection.execute(statement.returning(background_jobs)).mappings().first()) is not None:
            return self._row_to_job(inserted)
        existing = connection.execute(select(background_jobs).where(
            background_jobs.c.idempotency_key == idempotency_key,
        ).with_for_update()).mappings().first()
        if existing is None:
            raise IntegrityError("background job insert conflict", {}, RuntimeError("conflicting row was not visible"))
        return self._validate_existing_job(connection, existing, marker, job_type, payload, reject_payload_mismatch)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(background_jobs).where(background_jobs.c.job_id == job_id)).mappings().first()
            if not row or job_is_tombstoned(connection, job_id):
                return None
        return self._row_to_job(row)

    def get_by_idempotency_key(
        self, idempotency_key: str, *, connection: Connection | None = None, lock: bool = False,
    ) -> dict[str, Any] | None:
        if not idempotency_key:
            return None

        def _query(conn: Connection) -> dict[str, Any] | None:
            q = select(background_jobs).where(background_jobs.c.idempotency_key == idempotency_key)
            row = conn.execute(q.with_for_update() if lock else q).mappings().first()
            if not row or job_is_tombstoned(conn, str(row["job_id"])):
                return None
            return self._row_to_job(row)

        if connection is not None:
            return _query(connection)
        with self.engine.connect() as active:
            return _query(active)

    def latest_for_payload(self, job_type: str, key: str, value: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(background_jobs).where(
                background_jobs.c.job_type == job_type,
                background_jobs.c.payload_json[key].as_string() == value,
            ).order_by(background_jobs.c.created_at.desc()).limit(1)).mappings().first()
            if not row or job_is_tombstoned(connection, str(row["job_id"])):
                return None
        return self._row_to_job(row)

    def get_jobs_by_ids(self, job_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = [jid for jid in dict.fromkeys(job_ids) if jid]
        if not ids:
            return {}
        with self.engine.connect() as connection:
            rows = connection.execute(select(background_jobs).where(background_jobs.c.job_id.in_(ids))).mappings().all()
            if not rows:
                return {}
            retired = tombstoned_job_ids(connection)
            return {str(r["job_id"]): self._row_to_job(r) for r in rows if str(r["job_id"]) not in retired}

    def get_by_idempotency_keys(self, idempotency_keys: Iterable[str]) -> dict[str, dict[str, Any]]:
        keys = [k for k in dict.fromkeys(idempotency_keys) if k]
        if not keys:
            return {}
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(background_jobs).where(background_jobs.c.idempotency_key.in_(keys))
            ).mappings().all()
            if not rows:
                return {}
            retired = tombstoned_job_ids(connection)
            return {
                str(r["idempotency_key"]): self._row_to_job(r)
                for r in rows
                if r["idempotency_key"] and str(r["job_id"]) not in retired
            }

    def list_jobs(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if status is not None and status not in JOB_STATUSES:
            raise ValueError(f"未知任务状态：{status}")
        query = select(background_jobs).order_by(background_jobs.c.created_at.desc()).limit(min(limit, 200))
        if status:
            query = query.where(background_jobs.c.status == status)
        with self.engine.connect() as connection:
            rows = connection.execute(query).mappings().all()
            if not rows:
                return []
            retired = tombstoned_job_ids(connection)
            return [self._row_to_job(r) for r in rows if str(r["job_id"]) not in retired]

    def recover_expired_leases(self, *, now: float | None = None) -> int:
        timestamp = time.time() if now is None else now
        expired = (
            background_jobs.c.status == "running",
            background_jobs.c.lease_expires_at.is_not(None),
            background_jobs.c.lease_expires_at <= timestamp,
        )
        clear_lease = dict(lease_owner=None, lease_expires_at=None, updated_at=timestamp)
        with self.engine.begin() as connection:
            cancelled = connection.execute(update(background_jobs).where(
                *expired, background_jobs.c.cancel_requested.is_(True),
            ).values(status="cancelled", completed_at=timestamp, **clear_lease))
            exhausted = connection.execute(update(background_jobs).where(
                *expired, background_jobs.c.cancel_requested.is_(False),
                background_jobs.c.attempt_count >= background_jobs.c.max_attempts,
            ).values(
                status="failed", completed_at=timestamp, progress=100, message="Worker 中断，处理失败",
                last_error_json={"type": "WorkerLeaseExpired", "code": "worker_lease_expired",
                                 "message": "Worker 租约过期且已达到最大尝试次数", "retryable": True},
                **clear_lease,
            ))
            requeued = connection.execute(update(background_jobs).where(
                *expired, background_jobs.c.cancel_requested.is_(False),
                background_jobs.c.attempt_count < background_jobs.c.max_attempts,
            ).values(status="queued", **clear_lease))
        return int(cancelled.rowcount or 0) + int(exhausted.rowcount or 0) + int(requeued.rowcount or 0)

    def claim_next(self, worker_id: str, *, lease_seconds: float = 60.0, now: float | None = None) -> dict[str, Any] | None:
        if not worker_id:
            raise ValueError("worker_id 不能为空")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            eligible = or_(
                and_(background_jobs.c.status == "queued", background_jobs.c.attempt_count < background_jobs.c.max_attempts),
                and_(background_jobs.c.status == "running", background_jobs.c.lease_expires_at.is_not(None),
                     background_jobs.c.lease_expires_at <= timestamp),
            )
            row = connection.execute(
                select(background_jobs).where(eligible)
                .order_by(background_jobs.c.created_at, background_jobs.c.job_id).limit(1)
                .with_for_update(skip_locked=True)
            ).mappings().first()
            if not row:
                return None
            connection.execute(update(background_jobs).where(background_jobs.c.job_id == row["job_id"]).values(
                status="running", attempt_count=background_jobs.c.attempt_count + 1,
                lease_owner=worker_id, lease_expires_at=timestamp + lease_seconds,
                started_at=row["started_at"] or timestamp, updated_at=timestamp, progress=5, message="Worker 已开始处理",
            ))
            claimed = connection.execute(select(background_jobs).where(background_jobs.c.job_id == row["job_id"])).mappings().first()
            return self._row_to_job(claimed) if claimed else None

    def is_cancel_requested(self, job_id: str) -> bool:
        with self.engine.connect() as connection:
            return bool(connection.scalar(select(background_jobs.c.cancel_requested).where(background_jobs.c.job_id == job_id)))

    def execution_is_current(self, job_id: str, worker_id: str, attempt_count: int, *, now: float | None = None) -> bool:
        timestamp = time.time() if now is None else now
        with self.engine.connect() as connection:
            return connection.scalar(select(background_jobs.c.job_id).where(
                *self._lease_conditions(job_id, worker_id, expected_attempt_count=attempt_count, live_at=timestamp, not_cancelled=True)
            )) is not None

    def heartbeat(
        self, job_id: str, worker_id: str, *, lease_seconds: float = 60.0,
        expected_attempt_count: int | None = None, now: float | None = None,
    ) -> bool:
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            changed = connection.execute(update(background_jobs).where(
                *self._lease_conditions(job_id, worker_id, expected_attempt_count=expected_attempt_count, live_at=timestamp)
            ).values(lease_expires_at=timestamp + lease_seconds, updated_at=timestamp))
        return bool(changed.rowcount)

    def request_cancel(self, job_id: str, *, now: float | None = None, connection: Connection | None = None) -> dict[str, Any] | None:
        timestamp = time.time() if now is None else now
        if connection is None:
            with self.engine.begin() as active:
                self.request_cancel(job_id, now=timestamp, connection=active)
            return self.get_job(job_id)
        connection.execute(update(background_jobs).where(
            background_jobs.c.job_id == job_id, background_jobs.c.status == "queued",
        ).values(status="cancelled", cancel_requested=True, completed_at=timestamp, updated_at=timestamp, progress=100, message="已取消"))
        connection.execute(update(background_jobs).where(
            background_jobs.c.job_id == job_id, background_jobs.c.status == "running",
        ).values(cancel_requested=True, updated_at=timestamp, message="已请求取消，将在安全点停止"))
        row = connection.execute(select(background_jobs).where(background_jobs.c.job_id == job_id)).mappings().first()
        return self._row_to_job(row) if row else None

    cancel_job = request_cancel

    def retry_job(self, job_id: str, *, now: float | None = None) -> dict[str, Any] | None:
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            preview = connection.execute(select(background_jobs.c.payload_json).where(background_jobs.c.job_id == job_id)).mappings().first()
            payload = decode_json(preview["payload_json"]) if preview else {}
            upload_id = (payload.get("uploadId") or source_upload_id_for_payload(connection, payload)) if isinstance(payload, dict) else None
            marker = lock_upload_for_legacy_write(connection, str(upload_id))[1] if upload_id else None
            if job_id in tombstoned_ids(marker, "jobIds") or job_is_tombstoned(connection, job_id):
                return None
            row = connection.execute(select(
                background_jobs.c.status, background_jobs.c.attempt_count, background_jobs.c.max_attempts,
            ).where(background_jobs.c.job_id == job_id).with_for_update()).mappings().first()
            if not row or row["status"] != "failed":
                return None
            connection.execute(update(background_jobs).where(
                background_jobs.c.job_id == job_id, background_jobs.c.status == "failed",
            ).values(
                status="queued", cancel_requested=False, lease_owner=None, lease_expires_at=None,
                completed_at=None, updated_at=timestamp, progress=0, message="等待人工重试",
                max_attempts=max(row["max_attempts"], row["attempt_count"] + 1),
            ))
        return self.get_job(job_id)

    def update_progress(
        self, job_id: str, *, progress: int, message: str = "", worker_id: str | None = None,
        expected_attempt_count: int | None = None, now: float | None = None,
    ) -> dict[str, Any] | None:
        timestamp = time.time() if now is None else now
        conditions = (
            self._lease_conditions(job_id, worker_id, expected_attempt_count=expected_attempt_count, live_at=timestamp)
            if worker_id else [background_jobs.c.job_id == job_id]
        )
        with self.engine.begin() as connection:
            connection.execute(update(background_jobs).where(*conditions).values(
                progress=max(0, min(int(progress), 100)), message=message[:1000], updated_at=timestamp,
            ))
        return self.get_job(job_id)

    def mark_cancelled(
        self, job_id: str, worker_id: str, *, expected_attempt_count: int | None = None, now: float | None = None,
    ) -> dict[str, Any]:
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            changed = connection.execute(update(background_jobs).where(
                *self._lease_conditions(job_id, worker_id, expected_attempt_count=expected_attempt_count)
            ).values(
                status="cancelled", cancel_requested=True, lease_owner=None, lease_expires_at=None,
                completed_at=timestamp, updated_at=timestamp, progress=100, message="已取消",
            ))
        if changed.rowcount != 1:
            raise ValueError("任务不存在，或租约已不属于当前 Worker")
        return self.get_job(job_id)  # type: ignore[return-value]

    def complete_success(
        self, job_id: str, worker_id: str, result: Any = None, *,
        expected_attempt_count: int | None = None, now: float | None = None,
    ) -> dict[str, Any]:
        timestamp = time.time() if now is None else now
        with self.engine.begin() as connection:
            changed = connection.execute(update(background_jobs).where(
                *self._lease_conditions(job_id, worker_id, expected_attempt_count=expected_attempt_count, live_at=timestamp, not_cancelled=True)
            ).values(
                status="succeeded", result_json=result, last_error_json=None, lease_owner=None,
                lease_expires_at=None, completed_at=timestamp, updated_at=timestamp, progress=100, message="处理完成",
            ))
        if changed.rowcount != 1:
            raise ValueError("任务不存在、已取消，或租约已不属于当前 Worker")
        return self.get_job(job_id)  # type: ignore[return-value]

    def complete_failure(
        self, job_id: str, worker_id: str, error: dict[str, Any], *, retryable: bool,
        expected_attempt_count: int | None = None, now: float | None = None,
    ) -> dict[str, Any]:
        timestamp = time.time() if now is None else now
        conditions = self._lease_conditions(job_id, worker_id, expected_attempt_count=expected_attempt_count, live_at=timestamp)
        with self.engine.begin() as connection:
            row = connection.execute(select(
                background_jobs.c.attempt_count, background_jobs.c.max_attempts, background_jobs.c.cancel_requested,
            ).where(*conditions).with_for_update()).mappings().first()
            if not row:
                raise ValueError("任务不存在，或租约已不属于当前 Worker")
            if row["cancel_requested"]:
                changed = connection.execute(update(background_jobs).where(
                    *conditions, background_jobs.c.cancel_requested.is_(True),
                ).values(
                    status="cancelled", lease_owner=None, lease_expires_at=None,
                    completed_at=timestamp, updated_at=timestamp, progress=100, message="已取消",
                ))
                if changed.rowcount != 1:
                    raise ValueError("取消中的任务执行尝试已变化")
            else:
                should_retry = retryable and row["attempt_count"] < row["max_attempts"]
                values: dict[str, Any] = {
                    "status": "queued" if should_retry else "failed", "last_error_json": error,
                    "lease_owner": None, "lease_expires_at": None, "updated_at": timestamp,
                    "progress": 0 if should_retry else 100,
                    "message": "处理失败，等待重试" if should_retry else "处理失败",
                }
                if not should_retry:
                    values["completed_at"] = timestamp
                changed = connection.execute(update(background_jobs).where(
                    *conditions, background_jobs.c.cancel_requested.is_(False),
                ).values(**values))
                if changed.rowcount != 1:
                    raise ValueError("任务不存在，或执行尝试已不属于当前 Worker")
        return self.get_job(job_id)  # type: ignore[return-value]
