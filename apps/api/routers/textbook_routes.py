"""教材导入、分块上传与持久化资源的 HTTP 边界。

耗时 PDF 流程位于 :mod:`textbook_processing`。本模块只处理协议与传输校验，便于区分哪些规则必须在
接收请求前执行、哪些步骤将来可以原样迁移到后台 Worker。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from pypdf import PdfReader

from application.errors import AppError
from application.mistake_jobs import cleanup_queued_mistake_capture
from application.services.lesson_generation import (
    generate_lesson,
    generate_model_reply,
    lesson_store,
)
from application.services.textbook_processing import (
    MAX_FULL_PAPER_PAGES,
    MAX_FULL_PAPER_QUESTIONS,
    PDF_BATCH_PAGES,
    TextbookProcessingService,
)
from application.textbook_jobs import build_textbook_registry
from domain.chapters.material import classify_material
from domain.contracts.audit import (
    BackgroundJobSummary,
    QuestionEditResponse,
    QuestionRegenerationResponse,
    QuestionReviewQueueResponse,
    QuestionRevisionActivateResponse,
    ReviewQueueResponse,
    RevisionSummary,
    RunSummary,
    StageRerunResponse,
)
from domain.questions.contracts import (
    GUIDE_CARDS,
    HelpRequest,
    PdfUploadInitRequest,
    QuestionEditRequest,
    StudentTutorReply,
)
from domain.questions.student_view import student_mistake_item, student_tutor_reply
from infrastructure.files.file_storage import FileStorageError
from infrastructure.files.upload_registry import (
    UploadRegistry,
    resolve_inside_upload_root,
)
from infrastructure.runtime.job_snapshot import current_job_runtime_snapshot
from infrastructure.runtime.ocr_runtime import runtime as ocr_runtime
from observability import log_event
from persistence.app_store import get_application_store
from persistence.job_store import JobStore
from routers._common import SSE_HEADERS, format_sse
from routers.library_routes import build_library_router
from textbook_ocr import extract_pdf_text, resolve_ocr_text

router = APIRouter()
store = get_application_store()

ALLOWED_UPLOAD_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif",
    ".gif", ".bmp", ".tif", ".tiff", ".pdf",
}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
PDF_TAIL_CHECK_BYTES = 64 * 1024
UPLOAD_ROOT = store.upload_root

upload_registry = UploadRegistry(
    store=store,
    lesson_store=lesson_store,
    default_guide_cards=GUIDE_CARDS,
    pdf_tail_check_bytes=PDF_TAIL_CHECK_BYTES,
)
processing_service = TextbookProcessingService(
    store=store,
    upload_registry=upload_registry,
    ocr_runtime=ocr_runtime,
)
job_store = JobStore(engine=store.engine, data_root=store.root)
textbook_job_registry = build_textbook_registry(processing_service)

pdf_uploads = upload_registry.uploads
upload_job = upload_registry.get
upload_status = upload_registry.status
update_upload_job = upload_registry.update
validate_pdf_envelope = upload_registry.validate_pdf_envelope

ASSET_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
ARTIFACT_NAMES = frozenset({"source.md", "model-prompt.md"})
_JOB_SUMMARY_KEYS = (
    "jobId", "jobType", "status", "progress", "message", "attemptCount",
    "maxAttempts", "cancelRequested", "lastError", "result", "createdAt", "updatedAt",
    "startedAt", "completedAt",
)
_STUDENT_JOB_MESSAGES = {
    "queued": "等待识别",
    "running": "正在识别错题",
    "succeeded": "错题识别完成",
    "failed": "识别失败，可重试",
    "cancelled": "已取消",
}


def _restore_upload_file(upload_id: str, path: Path, label: str) -> None:
    if not getattr(store.file_assets, "enabled", False):
        return
    try:
        store.file_assets.restore_upload_file(upload_id, path)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=f"{label}不存在") from error
    except FileStorageError as error:
        raise HTTPException(status_code=503, detail=f"{label}暂不可恢复：{error}") from error


def _job_response(job: dict[str, Any], *, actor: dict[str, Any] | None = None) -> dict[str, Any]:
    """Expose a stable, JSON-safe job snapshot to API clients."""
    response = {key: job.get(key) for key in _JOB_SUMMARY_KEYS}
    if actor and actor.get("role") == "student":
        response["message"] = _STUDENT_JOB_MESSAGES.get(str(job.get("status")), "任务状态已更新")
        response["lastError"] = None
        result = job.get("result")
        response["result"] = (
            student_mistake_item(result)
            if isinstance(result, dict) and result.get("learnerId") == actor.get("learnerId")
            else None
        )
    return response


@router.post("/api/textbook/import")
async def import_textbook(
    file: UploadFile = File(...),
    sourceText: str = Form(default="", max_length=20_000),
    autoDetect: bool = Form(default=False),
) -> dict:
    """Route a page automatically when requested, preserving course sources on disk."""
    filename = Path(file.filename or "textbook-page").name
    suffix = Path(filename).suffix.lower()
    content_type = (file.content_type or "").lower()
    is_supported_mime = content_type.startswith("image/") or content_type == "application/pdf"
    if not is_supported_mime and suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise HTTPException(
            status_code=415,
            detail=f"不支持这个文件：{filename}（{content_type or '未提供 MIME'}）。请上传图片或 PDF。",
        )

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    await file.close()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件不能为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="教材页不能超过 10 MB")

    log_event(
        "textbook.import.started",
        filename=filename, content_type=content_type or "unknown", size_bytes=len(content),
    )
    extracted_text = ""
    if suffix == ".pdf" or content_type == "application/pdf":
        try:
            extracted_text = extract_pdf_text(PdfReader(BytesIO(content)))
        except Exception as error:
            raise HTTPException(status_code=422, detail=f"PDF 无法解析：{error}") from error

    if not sourceText.strip() and ocr_runtime.should_use_mineru():
        with tempfile.TemporaryDirectory(prefix="dotty-ocr-input-") as input_dir:
            source_path = Path(input_dir) / filename
            source_path.write_bytes(content)
            lesson_source, ocr_run = resolve_ocr_text(sourceText, extracted_text, source_path)
    else:
        lesson_source, ocr_run = resolve_ocr_text(sourceText, extracted_text)

    digest = hashlib.sha256(content).hexdigest()
    detection = classify_material(filename, lesson_source) if autoDetect else None
    if detection and detection["kind"] != "paper":
        return processing_service.preserve_material_page(
            filename=filename, content_type=content_type, content=content,
            source=lesson_source, ocr_run=ocr_run, detection=detection,
        )
    payload, guide_cards, model_run = generate_lesson(lesson_source)
    log_event(
        "textbook.import.completed",
        filename=filename, size_bytes=len(content),
        ocr_provider=ocr_run.get("provider"), model_provider=model_run.get("provider"),
    )
    return {
        "importId": f"page-{digest[:12]}",
        "filename": filename,
        "contentType": content_type or "application/octet-stream",
        "size": len(content),
        "stored": False,
        **({"materialKind": detection["kind"], "detectionReason": detection["reason"]} if detection else {}),
        "modelRun": model_run,
        "ocrRun": ocr_run,
        "stages": [
            {"id": "upload", "label": "文件校验", "status": "done"},
            {"id": "ocr", "label": "MinerU OCR / 文字层解析", "status": "done"},
            {"id": "structure", "label": "题目结构化", "status": "done"},
            {"id": "guides", "label": "引导卡生成", "status": "done"},
        ],
        "extraction": {
            "chapter": payload["question"]["chapter"],
            "knowledgePoint": payload["question"]["knowledgePoint"],
            "questionCount": 1,
            "formulaCount": 2,
            "guideCardCount": len(guide_cards),
            "confidence": 0.96,
            "mode": f"model-from-{ocr_run['provider']}" if lesson_source else "demo-seed-no-ocr",
        },
        "questionPayload": payload,
    }


@router.post("/api/uploads/init")
def init_pdf_upload(request: PdfUploadInitRequest) -> dict:
    """Create a content-addressed multipart PDF upload job."""
    filename = Path(request.filename).name
    if Path(filename).suffix.lower() != ".pdf" and request.contentType != "application/pdf":
        raise HTTPException(status_code=415, detail="分块上传目前只用于 PDF")
    if math.ceil(request.size / request.chunkSize) != request.totalChunks:
        raise HTTPException(status_code=400, detail="文件大小与分块数量不一致")

    upload_id = uuid.uuid4().hex
    directory = UPLOAD_ROOT / upload_id
    directory.mkdir(parents=True, exist_ok=False)
    now = time.time()
    job: dict[str, Any] = {
        "uploadId": upload_id,
        "filename": filename,
        "contentType": request.contentType,
        "size": request.size,
        "chunkSize": request.chunkSize,
        "totalChunks": request.totalChunks,
        "sourceText": request.sourceText,
        "directory": directory,
        "status": "uploading",
        "progress": 0,
        "message": "等待上传 PDF 分块",
        "startedAt": now,
        "updatedAt": now,
        "result": None,
    }
    pdf_uploads[upload_id] = job
    store.save_job(job)
    log_event(
        "upload.initialized",
        upload_id=upload_id, filename=filename, size_bytes=request.size, total_chunks=request.totalChunks,
    )
    return upload_status(job)


@router.put("/api/uploads/{upload_id}/chunks/{index}")
async def upload_pdf_chunk(upload_id: str, index: int, request: Request) -> dict:
    """Persist exactly one bounded chunk after validating its expected size."""
    job = upload_job(upload_id)
    if job["status"] == "complete":
        raise HTTPException(status_code=409, detail="这个上传任务已经完成")
    if index < 0 or index >= job["totalChunks"]:
        raise HTTPException(status_code=400, detail="分块序号超出范围")

    content = await request.body()
    expected_size = (
        job["size"] - job["chunkSize"] * index
        if index == job["totalChunks"] - 1
        else job["chunkSize"]
    )
    if len(content) != expected_size:
        raise HTTPException(
            status_code=400,
            detail=f"第 {index + 1} 块大小不正确：收到 {len(content)}，应为 {expected_size}",
        )

    chunk_path = job["directory"] / f"chunk-{index:06d}.part"
    chunk_path.write_bytes(content)
    if getattr(store.file_assets, "enabled", False):
        try:
            store.file_assets.persist_upload_file(upload_id, chunk_path, content_type="application/pdf")
        except Exception as error:
            detail = str(error) if isinstance(error, (FileStorageError, FileNotFoundError)) else "请稍后重试"
            raise HTTPException(status_code=503, detail=f"PDF 分块未能完成远端持久化：{detail}") from error
    uploaded_count = len(list(job["directory"].glob("chunk-*.part")))
    update_upload_job(
        job, "uploading",
        round(uploaded_count / job["totalChunks"] * 20),
        f"已上传 {uploaded_count}/{job['totalChunks']} 个分块",
    )
    log_event(
        "upload.chunk.received",
        level=10, upload_id=upload_id, chunk_index=index, chunk_bytes=len(content),
        uploaded_chunks=uploaded_count, total_chunks=job["totalChunks"],
    )
    return {"uploadId": upload_id, "index": index, "received": len(content), "uploadedCount": uploaded_count}


@router.get("/api/uploads/{upload_id}/status")
def get_pdf_upload_status(upload_id: str) -> dict:
    """Return a serializable progress snapshot for frontend polling."""
    return upload_status(upload_job(upload_id))


@router.get("/api/jobs/{job_id}", response_model=BackgroundJobSummary)
def get_background_job(job_id: str, request: Request) -> dict[str, Any]:
    job = job_store.get_job(job_id)
    if not job:
        raise AppError("后台任务不存在", status_code=404, error_code="JOB_NOT_FOUND")
    return _job_response(job, actor=getattr(request.state, "actor", None))


@router.get("/api/jobs/{job_id}/events")
async def stream_background_job_events(
    job_id: str,
    request: Request,
    poll_interval_ms: int = Query(default=300, ge=100, le=2000),
    max_seconds: int = Query(default=300, ge=5, le=600),
) -> StreamingResponse:
    """Stream background job progress via SSE until terminal status or timeout."""
    initial = job_store.get_job(job_id)
    if not initial:
        raise AppError("后台任务不存在", status_code=404, error_code="JOB_NOT_FOUND")
    actor = getattr(request.state, "actor", None)
    terminal_statuses = frozenset({"succeeded", "failed", "cancelled"})

    async def event_stream() -> AsyncIterator[str]:
        deadline = time.monotonic() + float(max_seconds)
        last_keepalive = time.monotonic()
        last_signature: tuple[Any, ...] | None = None
        current: dict[str, Any] | None = initial
        interval = poll_interval_ms / 1000.0
        while True:
            if current is None:
                yield format_sse("error", {"code": "JOB_NOT_FOUND", "message": "后台任务不存在"})
                return
            snapshot = _job_response(current, actor=actor)
            signature = (snapshot.get("status"), snapshot.get("progress"), snapshot.get("message"), snapshot.get("updatedAt"))
            if signature != last_signature:
                event_name = "complete" if snapshot.get("status") in terminal_statuses else "progress"
                yield format_sse(event_name, snapshot)
                last_signature = signature
                last_keepalive = time.monotonic()
                if event_name == "complete":
                    return
            now = time.monotonic()
            if now >= deadline or await request.is_disconnected():
                return
            if now - last_keepalive >= 15.0:
                yield ": keepalive\n\n"
                last_keepalive = now
            await asyncio.sleep(interval)
            current = await asyncio.to_thread(job_store.get_job, job_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/api/jobs/{job_id}/cancel", response_model=BackgroundJobSummary)
def cancel_background_job(job_id: str, request: Request) -> dict[str, Any]:
    job = job_store.request_cancel(job_id)
    if not job:
        raise AppError("后台任务不存在", status_code=404, error_code="JOB_NOT_FOUND")
    if job["status"] == "cancelled":
        cleanup_queued_mistake_capture(job, data_root=job_store.root)
    return _job_response(job, actor=getattr(request.state, "actor", None))


@router.post("/api/jobs/{job_id}/retry", response_model=BackgroundJobSummary)
def retry_background_job(job_id: str, request: Request) -> dict[str, Any]:
    job = job_store.retry_job(job_id)
    if not job:
        raise AppError("只有失败任务可以重试", status_code=409, error_code="JOB_NOT_RETRYABLE")
    return _job_response(job, actor=getattr(request.state, "actor", None))


@router.post("/api/uploads/{upload_id}/complete", status_code=202, response_model=BackgroundJobSummary)
def complete_pdf_upload(
    upload_id: str,
    autoDetect: bool = False,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """注册合并/OCR/整本生成任务；全部长流程由独立 Worker 执行。"""
    upload_job(upload_id)
    key = idempotency_key if isinstance(idempotency_key, str) else None
    job = job_store.create_job(
        "textbook.upload.complete",
        {
            "uploadId": upload_id,
            "generateFullPaper": True,
            "autoDetect": autoDetect,
            "runtimeSnapshot": current_job_runtime_snapshot(),
        },
        idempotency_key=key or f"textbook-upload-complete:{upload_id}",
    )
    return _job_response(job)


@router.post("/api/uploads/{upload_id}/full-paper", status_code=202, response_model=BackgroundJobSummary)
def generate_full_paper(
    upload_id: str,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Queue bounded whole-paper generation after the fast five-question preview."""
    job = upload_job(upload_id)
    if job.get("status") != "complete" or not job.get("result"):
        raise HTTPException(status_code=409, detail="请先完成教材首批处理")
    key = idempotency_key if isinstance(idempotency_key, str) else None
    queued = job_store.create_job(
        "textbook.paper.generate",
        {"uploadId": upload_id, "runtimeSnapshot": current_job_runtime_snapshot()},
        idempotency_key=key or f"textbook-full-paper:{upload_id}",
    )
    return _job_response(queued)


@router.get("/api/uploads/{upload_id}/full-paper/summary")
def get_full_paper_summary(upload_id: str) -> dict[str, Any]:
    """Return the durable per-batch summary persisted by the running Worker."""
    job = upload_job(upload_id)
    result = job.get("result") or {}
    summary = result.get("fullPaper")
    latest = next(
        (
            item for item in job_store.list_jobs(limit=200)
            if item.get("jobType") == "textbook.paper.generate"
            and (item.get("payload") or {}).get("uploadId") == upload_id
        ),
        None,
    )
    if not summary:
        if not latest:
            raise HTTPException(status_code=404, detail="整卷任务尚未创建")
        summary = {
            "totalBatches": len(result.get("batches") or []),
            "processedBatches": 0,
            "succeededBatches": 0,
            "failedBatches": 0,
            "quarantinedQuestions": 0,
            "skippedBatches": 0,
            "questionCount": 0,
            "questionLimit": MAX_FULL_PAPER_QUESTIONS,
            "limitReached": False,
            "batches": [],
        }
    if result.get("qualityReport") and not summary.get("qualityReport"):
        summary["qualityReport"] = result["qualityReport"]
    return {
        "uploadId": upload_id,
        "job": _job_response(latest) if latest else None,
        "summary": summary,
        "examIRByBatch": result.get("examIRByBatch") or {},
        "questionPayloads": (result.get("questionPayloads") or [])[:MAX_FULL_PAPER_QUESTIONS],
    }


@router.post("/api/help", response_model=StudentTutorReply)
def get_help(request: HelpRequest) -> StudentTutorReply:
    """Generate one answer/help turn and emit assessment telemetry."""
    started = time.perf_counter()
    if request.publicationId:
        publication = store.load_publication(request.publicationId)
        if not publication or publication.get("status") != "published":
            raise HTTPException(status_code=404, detail="已发布互动试卷不存在")
        lesson = next((
            item for item in publication.get("lessons", [])
            if (item.get("questionPayload") or {}).get("question", {}).get("id") == request.questionId
        ), None)
        if not lesson:
            raise HTTPException(status_code=404, detail="互动试卷题目不存在")
        payload = lesson.get("questionPayload") or {}
        question = payload.get("question") or {}
        guide_cards = lesson.get("guideCards") or [{
            "level": 0,
            "stuckAt": "需要从题目条件中找到下一步。",
            "knowledge": [question.get("knowledgePoint") or "当前知识点"],
            "hint": "先圈出题目给出的已知量，再判断要使用的关系。",
            "question": "题目已经给出了哪些量，要求你求什么？",
            "canvasAction": "show-base",
        }]
        lesson_store[request.questionId] = {"payload": payload, "guideCards": guide_cards}
    reply = generate_model_reply(request)
    log_event(
        "help.completed",
        question_id=request.questionId, mode=request.mode, source=reply.source,
        assessment=reply.guideContext.get("assessment"),
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    return StudentTutorReply.model_validate(student_tutor_reply(reply.model_dump()))


@router.post("/api/uploads/{upload_id}/batches/{batch_id}/process", status_code=202, response_model=BackgroundJobSummary)
def process_pdf_batch(
    upload_id: str,
    batch_id: str,
    force: bool = False,
    refreshOcr: bool = False,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """快速注册一个批次任务；原同步服务仍由 Worker 调用。"""
    upload_job(upload_id)
    if not force:
        whole_paper_job = next(
            (
                item for item in job_store.list_jobs(limit=200)
                if (item.get("payload") or {}).get("uploadId") == upload_id
                and (
                    item.get("jobType") == "textbook.paper.generate"
                    or (
                        item.get("jobType") == "textbook.upload.complete"
                        and (item.get("payload") or {}).get("generateFullPaper") is True
                    )
                )
                and item.get("status") in {"queued", "running", "succeeded"}
            ),
            None,
        )
        if whole_paper_job:
            raise HTTPException(status_code=409, detail="整本试卷任务已在处理或已完成，请等待其结果")
    key = idempotency_key if isinstance(idempotency_key, str) else None
    job = job_store.create_job(
        "textbook.batch.process",
        {
            "uploadId": upload_id,
            "batchId": batch_id,
            "force": force,
            "refreshOcr": refreshOcr,
            "runtimeSnapshot": current_job_runtime_snapshot(),
        },
        idempotency_key=key or f"textbook-batch:{upload_id}:{batch_id}:{int(force)}:{int(refreshOcr)}",
    )
    return _job_response(job)


@router.post("/api/uploads/{upload_id}/questions/{question_source_key}/regenerate", response_model=QuestionRegenerationResponse)
def regenerate_question(upload_id: str, question_source_key: str, refreshOcr: bool = False) -> dict[str, Any]:
    """只修复一题；需要重新识别页面时由调用方显式传 refreshOcr。"""
    return processing_service.regenerate_question(upload_id, question_source_key, refresh_ocr=refreshOcr)


@router.patch("/api/uploads/{upload_id}/questions/{question_source_key}", response_model=QuestionEditResponse)
def edit_question(upload_id: str, question_source_key: str, request: QuestionEditRequest) -> dict[str, Any]:
    """人工编辑题目内容字段；乐观并发冲突返回 409 并带回服务端最新版本。"""
    return processing_service.edit_question(
        upload_id,
        question_source_key,
        base_revision_id=request.baseRevisionId,
        question_patch=request.model_dump(exclude={"baseRevisionId", "guideCards"}, exclude_unset=True),
        guide_cards_patch=[card.model_dump() for card in request.guideCards] if request.guideCards is not None else None,
    )


@router.post("/api/uploads/{upload_id}/questions/{question_source_key}/revisions/{revision_id}/activate", response_model=QuestionRevisionActivateResponse)
def activate_question_revision(upload_id: str, question_source_key: str, revision_id: str) -> dict[str, Any]:
    """把题目当前展示版本回滚/指向某个历史修订，不追加新的 revision。"""
    return processing_service.activate_question_revision(upload_id, question_source_key, revision_id)


@router.get("/api/uploads/{upload_id}/review-queue", response_model=ReviewQueueResponse)
def get_review_queue(upload_id: str) -> dict[str, Any]:
    """返回一个上传任务中需要人工关注的题目审核队列。"""
    job = upload_job(upload_id)
    payloads = job.get("batchPayloads") or {
        str(item.get("question", {}).get("sourceQuestionKey")): item
        for item in (job.get("result") or {}).get("questionPayloads", [])
        if isinstance(item, dict) and item.get("question", {}).get("sourceQuestionKey")
    }
    return {"uploadId": upload_id, "items": [processing_service.review_queue(upload_id, key) for key in payloads]}


@router.get("/api/uploads/{upload_id}/review-queue/{question_source_key}", response_model=QuestionReviewQueueResponse)
def get_question_review_queue(upload_id: str, question_source_key: str) -> dict[str, Any]:
    return processing_service.review_queue(upload_id, question_source_key)


@router.post("/api/uploads/{upload_id}/questions/{question_source_key}/stages/{stage}/rerun", response_model=StageRerunResponse)
def rerun_question_stage(upload_id: str, question_source_key: str, stage: str) -> dict[str, Any]:
    return processing_service.rerun_stage(upload_id, question_source_key, stage)


@router.get("/api/runs/{run_id}", response_model=RunSummary)
def get_run_snapshot(run_id: str) -> dict[str, Any]:
    snapshot = store.get_run_snapshot(run_id)
    if not snapshot:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return snapshot


@router.get("/api/uploads/{upload_id}/questions/{question_source_key}/revisions", response_model=list[RevisionSummary])
def list_question_revisions(upload_id: str, question_source_key: str) -> list[dict[str, Any]]:
    return store.list_question_revisions(upload_id, question_source_key)


@router.get("/api/uploads/{upload_id}/assets/{batch_id}/{filename}")
def get_pdf_asset(upload_id: str, batch_id: str, filename: str) -> FileResponse:
    """Serve only raster assets located inside the requested batch directory."""
    asset_path = resolve_inside_upload_root(upload_job(upload_id)["directory"] / "assets", batch_id, filename)
    if asset_path is not None:
        _restore_upload_file(upload_id, asset_path, "题目图片")
    if asset_path is None or not asset_path.is_file():
        raise HTTPException(status_code=404, detail="题目图片不存在")
    if asset_path.suffix.lower() not in ASSET_SUFFIXES:
        raise HTTPException(status_code=415, detail="不支持的题目资源类型")
    return FileResponse(asset_path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("/api/uploads/{upload_id}/artifacts/{batch_id}/{filename}")
def get_pdf_artifact(upload_id: str, batch_id: str, filename: str) -> FileResponse:
    """Expose a small allowlist of review artifacts without directory access."""
    artifact_path = resolve_inside_upload_root(upload_job(upload_id)["directory"] / "assets", batch_id, filename)
    if artifact_path is not None and artifact_path.name in ARTIFACT_NAMES:
        _restore_upload_file(upload_id, artifact_path, "中间产物")
    if artifact_path is None or artifact_path.name not in ARTIFACT_NAMES or not artifact_path.is_file():
        raise HTTPException(status_code=404, detail="中间产物不存在")
    return FileResponse(artifact_path, media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-store"})


router.include_router(build_library_router(
    job_store=job_store,
    store=store,
    upload_registry=upload_registry,
    lesson_store=lesson_store,
))


__all__ = [
    "MAX_FULL_PAPER_PAGES",
    "MAX_FULL_PAPER_QUESTIONS",
    "PDF_BATCH_PAGES",
    "complete_pdf_upload",
    "generate_full_paper",
    "pdf_uploads",
    "process_pdf_batch",
    "router",
]
