"""HTTP routes for image capture, confirmation and the personal mistake book."""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from application.mistake_jobs import mistake_id_for_capture
from auth_context import learner_for_request, require_owner
from domain.contracts.mistake import MistakeArchiveRequest, MistakeConfirmation
from domain.questions.student_view import student_mistake_item
from infrastructure.files.file_storage import FileStorageError
from infrastructure.runtime.job_snapshot import current_job_runtime_snapshot
from mistake_recognition import should_auto_confirm_mistake
from observability import log_event

MAX_MISTAKE_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp", ".tif", ".tiff"}
ALLOWED_IMAGE_MIME_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/heic", "image/heif",
    "image/gif", "image/bmp", "image/tiff",
}
_IMPORT_JOB_KEYS = (
    "jobId", "status", "progress", "message", "attemptCount", "maxAttempts",
    "cancelRequested", "lastError", "result", "createdAt", "updatedAt",
    "startedAt", "completedAt",
)
RecognizeMistake = Callable[[Path, str, Path, str], tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]]]
ArchiveCleanup = Callable[[str, str], int | None]


async def _read_mistake_image(file: UploadFile) -> tuple[str, str, str, bytes]:
    filename = Path(file.filename or "mistake-image").name
    suffix = Path(filename).suffix.lower()
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_IMAGE_MIME_TYPES and suffix not in ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(status_code=415, detail="错题录入目前只支持单张图片")
    content = await file.read(MAX_MISTAKE_IMAGE_BYTES + 1)
    await file.close()
    if not content:
        raise HTTPException(status_code=400, detail="上传图片不能为空")
    if len(content) > MAX_MISTAKE_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="错题图片不能超过 10 MB")
    return filename, suffix, content_type, content


def build_mistake_router(
    *, store: Any, recognize: RecognizeMistake,
    archive_cleanup: ArchiveCleanup | None = None,
    job_store: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/mistakes", tags=["mistakes"])

    def persist_or_503(learner_id: str, mistake_id: str, directory: Path, label: str) -> None:
        persist = getattr(store, "persist_capture_files", None)
        if not callable(persist):
            return
        try:
            persist(learner_id, mistake_id, directory)
        except Exception as error:
            shutil.rmtree(directory, ignore_errors=True)
            detail = str(error) if isinstance(error, (ValueError, FileStorageError)) else "请稍后重试"
            raise HTTPException(status_code=503, detail=f"{label}未能完成远端持久化：{detail}") from error

    def require_owned_mistake(request: Request, mistake_id: str) -> dict[str, Any]:
        item = store.get(mistake_id)
        if not item:
            raise HTTPException(status_code=404, detail="错题不存在")
        require_owner(request, str(item.get("learnerId") or ""))
        return item

    @router.post("/import")
    async def import_mistake(
        request: Request,
        file: UploadFile = File(...),
        sourceText: str = Form(default="", max_length=20_000),
        originalAnswer: str = Form(default="", max_length=2_000),
        learnerId: str | None = Form(default=None, min_length=1, max_length=128),
        autoConfirm: bool = Form(default=False),
    ) -> dict[str, Any]:
        learnerId = learner_for_request(request, learnerId)
        filename, suffix, content_type, content = await _read_mistake_image(file)
        mistake_id = uuid.uuid4().hex
        directory = store.item_directory(mistake_id)
        source_path = directory / f"source{suffix or '.jpg'}"
        source_path.write_bytes(content)
        persist_or_503(learnerId, mistake_id, directory, "错题原图")
        log_event("mistake.import.started", mistake_id=mistake_id, filename=filename, size_bytes=len(content))
        try:
            payload, guide_cards, ocr_run, model_run = recognize(
                source_path, sourceText, directory / "assets", f"/api/mistakes/{mistake_id}/assets",
            )
        except Exception as error:
            log_event(
                "mistake.import.failed",
                level=40, mistake_id=mistake_id, error_type=type(error).__name__,
                error=str(error)[:300], exc_info=True,
            )
            shutil.rmtree(directory, ignore_errors=True)
            raise HTTPException(status_code=422, detail=f"错题识别失败：{error}") from error

        question = payload.get("question", {})
        persist_or_503(learnerId, mistake_id, directory, "错题识别素材")
        auto_confirmed = autoConfirm and should_auto_confirm_mistake(
            payload, ocr_run, model_run, has_manual_source_text=bool(sourceText.strip()),
        )
        detected_answer = str(ocr_run.get("detectedStudentAnswer") or "").strip()
        effective_original_answer = originalAnswer.strip() or detected_answer
        now = time.time()
        item = store.create({
            "mistakeId": mistake_id,
            "learnerId": learnerId,
            "sourceFilename": filename,
            "contentType": content_type or "application/octet-stream",
            "sourceImagePath": str(source_path),
            "sourceImageUrl": f"/api/mistakes/{mistake_id}/source",
            "questionPayload": payload,
            "guideCards": guide_cards,
            "ocrRun": ocr_run,
            "modelRun": model_run,
            "originalAnswer": effective_original_answer,
            "subject": str(question.get("subject") or "数学"),
            "gradeBand": str(question.get("gradeBand") or "初中"),
            "chapter": str(question.get("chapter") or "待确认"),
            "knowledgePoint": str(question.get("knowledgePoint") or "待确认"),
            "status": "unmastered" if auto_confirmed else "pending_confirmation",
            "createdAt": now,
            "updatedAt": now,
        })
        log_event(
            "mistake.import.completed",
            mistake_id=mistake_id,
            ocr_provider=ocr_run.get("provider"),
            model_provider=model_run.get("provider"),
            auto_confirmed=auto_confirmed,
        )
        return student_mistake_item(item)

    @router.post("/import-jobs", status_code=202)
    async def queue_mistake_import(
        request: Request,
        file: UploadFile = File(...),
        sourceText: str = Form(default="", max_length=20_000),
        originalAnswer: str = Form(default="", max_length=2_000),
        learnerId: str | None = Form(default=None, min_length=1, max_length=128),
        captureId: str = Form(..., min_length=1, max_length=128),
        autoConfirm: bool = Form(default=False),
    ) -> dict[str, Any]:
        """Persist the capture and enqueue OCR/model work on the shared Worker."""
        learnerId = learner_for_request(request, learnerId)
        if job_store is None:
            raise HTTPException(status_code=503, detail="错题后台任务暂不可用")
        capture_id = captureId.strip()
        if not capture_id:
            raise HTTPException(status_code=422, detail="captureId 不能为空")
        idempotency_key = f"mistake-capture:{learnerId}:{capture_id}"
        existing = job_store.get_by_idempotency_key(idempotency_key)
        if existing:
            await file.close()
            return _import_job_response(existing, capture_id)

        filename, suffix, content_type, content = await _read_mistake_image(file)
        mistake_id = mistake_id_for_capture(capture_id, learnerId)
        job_id = uuid.uuid4().hex
        directory = store.item_directory(mistake_id) / job_id
        source_path = directory / f"source{suffix or '.jpg'}"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            source_path.write_bytes(content)
            persist_or_503(learnerId, mistake_id, directory, "错题原图")
            job = job_store.create_job(
                "mistake.image.import",
                {
                    "captureId": capture_id,
                    "mistakeId": mistake_id,
                    "learnerId": learnerId,
                    "filename": filename,
                    "contentType": content_type or "application/octet-stream",
                    "sourceText": sourceText,
                    "originalAnswer": originalAnswer,
                    "autoConfirm": bool(autoConfirm),
                    "sourcePath": f"mistakes/{mistake_id}/{job_id}/{source_path.name}",
                    "jobId": job_id,
                    "runtimeSnapshot": current_job_runtime_snapshot(),
                },
                idempotency_key=idempotency_key,
                max_attempts=3,
                job_id=job_id,
            )
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        if job["jobId"] != job_id:
            shutil.rmtree(directory, ignore_errors=True)
        log_event(
            "mistake.import.queued",
            capture_id=capture_id, job_id=job["jobId"], mistake_id=mistake_id, size_bytes=len(content),
        )
        return _import_job_response(job, capture_id)

    @router.get("")
    def list_mistakes(
        request: Request, learnerId: str | None = None, includeArchived: bool = False,
    ) -> dict[str, Any]:
        learnerId = learner_for_request(request, learnerId)
        return {
            "learnerId": learnerId,
            "items": [student_mistake_item(item) for item in store.list(learnerId, include_archived=includeArchived)],
        }

    @router.get("/{mistake_id}")
    def get_mistake(request: Request, mistake_id: str) -> dict[str, Any]:
        return student_mistake_item(require_owned_mistake(request, mistake_id))

    @router.patch("/{mistake_id}")
    def confirm_mistake(request: Request, mistake_id: str, confirmation: MistakeConfirmation) -> dict[str, Any]:
        require_owned_mistake(request, mistake_id)
        item = store.confirm(mistake_id, confirmation.model_dump())
        if not item:
            raise HTTPException(status_code=404, detail="错题不存在")
        log_event(
            "mistake.confirmed",
            mistake_id=mistake_id, knowledge_point=item["knowledgePoint"], error_reason=item["errorReason"],
        )
        return student_mistake_item(item)

    @router.patch("/{mistake_id}/archive")
    def archive_mistake(http_request: Request, mistake_id: str, request: MistakeArchiveRequest) -> dict[str, Any]:
        require_owned_mistake(http_request, mistake_id)
        item = store.set_archived(mistake_id, request.archived)
        if not item:
            raise HTTPException(status_code=404, detail="错题不存在")
        cleared_threads = (
            int(archive_cleanup(item["mistakeId"], item["learnerId"]) or 0)
            if request.archived and archive_cleanup
            else 0
        )
        log_event(
            "mistake.archived", mistake_id=mistake_id, archived=request.archived,
            cleared_tutor_threads=cleared_threads,
        )
        return student_mistake_item(item)

    @router.get("/{mistake_id}/source", response_class=FileResponse)
    def get_mistake_source(request: Request, mistake_id: str) -> FileResponse:
        item = require_owned_mistake(request, mistake_id)
        try:
            path = store.source_path(mistake_id)
        except FileStorageError as error:
            raise HTTPException(status_code=503, detail=f"错题原图暂不可恢复：{error}") from error
        if not path or not path.is_file():
            raise HTTPException(status_code=404, detail="错题原图不存在")
        return FileResponse(path, media_type=item["contentType"], filename=item["sourceFilename"])

    @router.get("/{mistake_id}/assets/{filename}", response_class=FileResponse)
    def get_mistake_asset(request: Request, mistake_id: str, filename: str) -> FileResponse:
        safe_name = Path(filename).name
        if safe_name != filename:
            raise HTTPException(status_code=400, detail="资源名称无效")
        item = require_owned_mistake(request, mistake_id)
        try:
            resolve_asset = getattr(store, "asset_path", None)
            if callable(resolve_asset):
                path = resolve_asset(mistake_id, safe_name)
            else:
                source_path = Path(str(item.get("sourceImagePath") or "")).expanduser().resolve()
                path = source_path.parent / "assets" / safe_name if store.mistake_root.resolve() in source_path.parents else None
        except FileStorageError as error:
            raise HTTPException(status_code=503, detail=f"错题识别图片暂不可恢复：{error}") from error
        if not isinstance(path, Path) or not path.is_file():
            raise HTTPException(status_code=404, detail="错题资源不存在")
        return FileResponse(path)

    return router


_public_item = student_mistake_item


def _import_job_response(job: dict[str, Any], capture_id: str) -> dict[str, Any]:
    return {"captureId": capture_id, **{key: job[key] for key in _IMPORT_JOB_KEYS}}
