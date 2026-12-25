"""Shared primitives, systemic failure detection, and snapshot sync for textbook processing."""

from __future__ import annotations

import hashlib
import os
import re
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from application.job_worker import JobCancelled
from domain.contracts.lesson import lesson_document_from_payload
from observability import log_event
from run_audit import RunAudit
from textbook_ocr_pipeline import resolve_routed_ocr_source

PDF_BATCH_PAGES = 5


def _bounded_env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    """Read an operator limit without allowing a client or unsafe env to widen it."""
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


MAX_FULL_PAPER_PAGES = _bounded_env_int("DOTTY_MAX_FULL_PAPER_PAGES", 50, minimum=1, maximum=50)
MAX_FULL_PAPER_QUESTIONS = _bounded_env_int("DOTTY_MAX_FULL_PAPER_QUESTIONS", 100, minimum=1, maximum=100)
SYSTEMIC_FAILURE_HALT_THRESHOLD = _bounded_env_int("DOTTY_SYSTEMIC_FAILURE_HALT_THRESHOLD", 3, minimum=1, maximum=20)

_HTTP_STATUS_TEXT = re.compile(
    r"\b(?:http|status|status_code|statuscode|response|code)\b[\s:=/-]*([1-5]\d\d)\b"
    r"|\b(?:401|403)\s+(?:unauthorized|forbidden)\b"
    r"|\b429\s+too many requests\b"
)
_MARKER_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("rate_limit", ("rate limit", "rate_limit", "too many requests", "限流")),
    ("quota_or_auth", ("unauthorized", "forbidden", "invalid_api_key", "invalid api key", "insufficient_quota", "quota", "api key", "过期", "配额")),
    ("upstream_timeout", ("timed out", "timeout", "deadline exceeded", "超时")),
)


def _textual_http_status(text: str) -> int | None:
    """只从明确的 HTTP 措辞里读取状态码，避免把题号/页码当成上游故障。"""
    match = _HTTP_STATUS_TEXT.search(text)
    if not match:
        return None
    if match.group(1):
        return int(match.group(1))
    if "unauthorized" in match.group(0):
        return 401
    return 403 if "forbidden" in match.group(0) else 429


def _classify_http_status(code: int, node: BaseException) -> tuple[str, str] | None:
    if code == 429:
        return "rate_limit", f"rate_limit: HTTP 429 {node}"[:300]
    if code in {401, 403}:
        return "quota_or_auth", f"quota_or_auth: HTTP {code} {node}"[:300]
    if code in {408, 504}:
        return "upstream_timeout", f"upstream_timeout: HTTP {code} {node}"[:300]
    return None


def _systemic_failure_signal(error: BaseException) -> tuple[str, str] | None:
    """识别一次批次失败是否属于系统性故障（429/401/403/408/504 或超时/配额/限流）。"""
    node: BaseException | None = error
    seen: set[int] = set()
    while node is not None and id(node) not in seen and len(seen) < 4:
        seen.add(id(node))
        if isinstance(node, (subprocess.TimeoutExpired, socket.timeout, TimeoutError)):
            return "upstream_timeout", f"upstream_timeout: {node}"[:300]
        raw_status = getattr(node, "status_code", None)
        status_code = raw_status if isinstance(raw_status, int) else (
            getattr(node, "code", None) if isinstance(getattr(node, "code", None), int) else None
        )
        if status_code is not None and (signal := _classify_http_status(status_code, node)):
            return signal
        text = str(node).lower()
        if (textual := _textual_http_status(text)) is not None and (signal := _classify_http_status(textual, node)):
            return signal
        for category, markers in _MARKER_GROUPS:
            if any(marker in text for marker in markers):
                return category, f"{category}: {node}"[:300]
        node = node.__cause__ or node.__context__
    return None


class TextbookProcessingBase:
    """Shared store/registry helpers for upload merging, batch processing, and question edits."""

    _EDITABLE_QUESTION_FIELDS = (
        "prompt", "options", "correctAnswer", "correctAnswers",
        "objectiveType", "gateMode", "policyVersion",
    )

    def __init__(self, *, store: Any, upload_registry: Any, ocr_runtime: Any) -> None:
        self.store = store
        self.upload_registry = upload_registry
        self.ocr_runtime = ocr_runtime
        self.audit = RunAudit(store)

    def _resolve_ocr_source(self, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        """Indirection hook so facade-level test patches continue to intercept OCR."""
        return resolve_routed_ocr_source(**kwargs)

    def _file_assets(self) -> Any | None:
        assets = getattr(self.store, "file_assets", None)
        return assets if assets is not None and getattr(assets, "enabled", False) else None

    @staticmethod
    def _check_cancel(cancellation_check: Any) -> None:
        if cancellation_check and cancellation_check():
            raise JobCancelled()

    def _sha256_file(self, path: Path, *, cancellation_check: Any = None) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source_file:
            while block := source_file.read(1024 * 1024):
                self._check_cancel(cancellation_check)
                digest.update(block)
        return digest.hexdigest()

    def _require_completed_job(self, upload_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        job = self.upload_registry.get(upload_id)
        result = job.get("result")
        if job.get("status") != "complete" or not result:
            raise HTTPException(status_code=409, detail="请先完成教材首批处理")
        return job, result

    def _require_question_target(
        self, upload_id: str, source_question_key: str, *, missing_detail: str, require_batch: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str | None, dict[str, Any] | None]:
        job, result = self._require_completed_job(upload_id)
        old_payload = job.setdefault("batchPayloads", {}).get(source_question_key)
        if not old_payload:
            raise HTTPException(status_code=404, detail=missing_detail)
        batch_id = old_payload.get("question", {}).get("sourceBatchId")
        batch = next((item for item in result.get("batches", []) if item["id"] == batch_id), None)
        if require_batch and not batch:
            raise HTTPException(status_code=404, detail="没有找到题目所属批次")
        return job, result, old_payload, batch_id, batch

    @staticmethod
    @contextmanager
    def _lock_processing(job: dict[str, Any], lock_key: str, busy_detail: str):
        processing = job.setdefault("processingBatches", set())
        if lock_key in processing:
            raise HTTPException(status_code=409, detail=busy_detail)
        processing.add(lock_key)
        try:
            yield
        finally:
            processing.discard(lock_key)

    @staticmethod
    def _sync_question_snapshot(
        job: dict[str, Any],
        result: dict[str, Any],
        source_question_key: str,
        payload: dict[str, Any],
        guide_cards: list[dict[str, Any]],
        *,
        revision_id: str | None = None,
    ) -> None:
        job["batchPayloads"][source_question_key] = payload
        job.setdefault("batchGuideCards", {})[source_question_key] = guide_cards
        if revision_id is not None:
            job.setdefault("batchCurrentRevisionIds", {})[source_question_key] = revision_id
        result["questionPayload"] = payload
        ordered_keys = [
            key
            for current_batch in result.get("batches", [])
            for key in job.setdefault("batchQuestionKeys", {}).get(current_batch["id"], [])
        ]
        result["questionPayloads"] = [
            job["batchPayloads"][key] for key in ordered_keys if key in job["batchPayloads"]
        ]

    def _persist_lessons(
        self,
        upload_id: str,
        payloads: list[dict[str, Any]],
        guide_cards_list: list[list[dict[str, Any]]],
        *,
        run_id: str | None = None,
        operation: str = "initial_batch",
        replace_keys: list[str] | None = None,
        revision_source: str = "model_generated",
    ) -> list[dict[str, Any]]:
        """保存课程文档，并在一个事务中提交题目当前视图与 revision 证据。"""
        question_keys = [item["question"]["sourceQuestionKey"] for item in payloads]
        for item, cards in zip(payloads, guide_cards_list):
            self.store.save_lesson(lesson_document_from_payload(
                item,
                source_upload_id=upload_id,
                guide_cards=cards,
                allow_policy_metadata=revision_source == "manual_edit",
            ))
        if run_id:
            return self.store.append_revisions_and_save_questions(
                upload_id=upload_id,
                questions=list(zip(question_keys, payloads, guide_cards_list)),
                operation=operation,
                run_id=run_id,
                replace_keys=replace_keys,
                revision_source=revision_source,
            )
        self.store.save_questions(upload_id, list(zip(question_keys, payloads, guide_cards_list)))
        return []

    @staticmethod
    def _question_numbers(payloads: list[dict[str, Any]]) -> set[str]:
        """提取已生成题目的原始题号，用于跨批次 overlap 去重。"""
        numbers: set[str] = set()
        for payload in payloads:
            if match := re.match(r"\d{1,3}", str(payload.get("question", {}).get("questionNumber", "")).strip()):
                numbers.add(match.group(0))
        return numbers

    @staticmethod
    def _reconcile_batch_question_keys(job: dict[str, Any], result: dict[str, Any]) -> None:
        """Recover question-key mappings when an older snapshot only persisted a preview."""
        payload_store = job.setdefault("batchPayloads", {})
        job_keys = job.setdefault("batchQuestionKeys", {})
        result_keys = result.setdefault("batchQuestionKeys", {})
        for key in payload_store:
            if "-q-" not in key:
                continue
            batch_id = key.rsplit("-q-", 1)[0]
            for store in (job_keys, result_keys):
                bucket = store.setdefault(batch_id, [])
                if key not in bucket:
                    bucket.append(key)

    @staticmethod
    def _ordered_batch_payloads(
        job: dict[str, Any], result: dict[str, Any], *, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """按页面批次和 OCR 题目顺序组装题库，禁止用字符串键排序。"""
        payload_store = job.get("batchPayloads", {})
        key_store = job.get("batchQuestionKeys", {})
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for batch in result.get("batches", []):
            batch_id = batch.get("id")
            for key in key_store.get(batch_id) or result.get("batchQuestionKeys", {}).get(batch_id, []):
                payload = payload_store.get(key)
                if payload is None or key in seen:
                    continue
                seen.add(key)
                ordered.append(payload)
                if limit is not None and len(ordered) >= limit:
                    return ordered
        return ordered

    def _record_batch_failure(
        self, job: dict[str, Any], batch: dict[str, Any], batch_id: str, detail: str, error: Exception,
    ) -> None:
        """Keep the previous lesson usable when a later batch fails."""
        batch["status"] = "failed"
        batch["error"] = detail
        self.upload_registry.update(job, "complete", 100, f"批次处理失败，已保留原题：{detail}")
        log_event(
            "upload.batch.failed",
            level=40, upload_id=job.get("uploadId"), batch_id=batch_id,
            error_type=type(error).__name__, error=detail[:300], exc_info=True,
        )
