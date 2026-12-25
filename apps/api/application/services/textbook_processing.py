"""处理上传教材 PDF 的应用服务入口。

职责按生命周期拆分为三个子模块：
- ``textbook_base.py``：系统性故障识别、任务锁、快照同步与持久化原语
- ``textbook_batch_pipeline.py``：PDF 合并、批次 OCR、整卷熔断循环与批次处理
- ``textbook_question_review.py``：单题重生成、审核队列、阶段重跑、人工编辑与回滚
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
import uuid
from typing import Any

from fastapi import HTTPException
from pypdf import PdfReader

from application.services.lesson_generation import write_staged_prompt_artifact
from application.services.question_processing import process_question_sources
from application.services.textbook_base import (
    MAX_FULL_PAPER_PAGES,
    MAX_FULL_PAPER_QUESTIONS,
    PDF_BATCH_PAGES,
    SYSTEMIC_FAILURE_HALT_THRESHOLD,
    _bounded_env_int,
    _classify_http_status,
    _systemic_failure_signal,
    _textual_http_status,
)
from application.services.textbook_question_review import TextbookQuestionReviewMixin
from domain.chapters.material import classify_material, material_preview
from domain.questions.exam_ir import build_exam_ir
from domain.questions.quality import build_import_quality_report
from domain.questions.source import (
    MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
    MAX_QUESTIONS_PER_BATCH,
    limited_question_sources,
    split_question_sources,
)
from observability import log_event
from textbook_ocr_pipeline import resolve_routed_ocr_source


class TextbookProcessingService(TextbookQuestionReviewMixin):
    """协调一份 PDF 的 OCR、题目生成、批次状态和持久化。"""

    def _resolve_ocr_source(self, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        return resolve_routed_ocr_source(**kwargs)

    def preserve_material_page(
        self, *, filename: str, content_type: str, content: bytes,
        source: str, ocr_run: dict[str, Any], detection: dict[str, str],
    ) -> dict[str, Any]:
        """Keep original page uploads and OCR for the same source-bound chapter pipeline."""
        upload_id = uuid.uuid4().hex
        directory = self.store.upload_root / upload_id
        directory.mkdir(parents=True, exist_ok=False)
        suffix = os.path.splitext(filename)[1].lower()
        is_pdf = suffix == ".pdf" or content_type == "application/pdf"
        original = directory / ("source.pdf" if is_pdf else "original" + suffix)
        original.write_bytes(content)
        page_count = 1
        if is_pdf:
            reader = PdfReader(original)
            page_count = len(reader.pages)
            source = "\n\n".join(f"<!-- page {i + 1} -->\n{p.extract_text() or ''}" for i, p in enumerate(reader.pages))
        else:
            source = f"<!-- page 1 -->\n{source}"
        now = time.time()
        job = {
            "uploadId": upload_id, "importId": f"page-{hashlib.sha256(content).hexdigest()[:12]}",
            "filename": filename, "contentType": content_type or "application/octet-stream",
            "size": len(content), "directory": directory, "chunkSize": len(content), "totalChunks": 1,
            "status": "complete", "progress": 100, "message": "教材原文已识别",
            "startedAt": now, "updatedAt": now, "completedAt": now, "sourceText": source,
        }
        job["result"] = material_preview(job, source, ocr_run, detection, page_count)
        if assets := self._file_assets():
            assets.persist_upload_namespace(upload_id, directory)
        self.store.save_job(job)
        self.upload_registry.uploads[upload_id] = job
        return job["result"]

    def complete_upload(
        self,
        upload_id: str,
        *,
        cancellation_check: Any = None,
        question_limit: int = MAX_QUESTIONS_PER_BATCH,
        auto_detect: bool = False,
    ) -> dict[str, Any]:
        """合并全部分块、验证 PDF，并处理首个页面批次。"""
        first_batch_question_limit = max(1, min(int(question_limit), MAX_FULL_PAPER_QUESTIONS_PER_BATCH))
        job = self.upload_registry.get(upload_id)
        self._check_cancel(cancellation_check)
        log_event("upload.processing.started", upload_id=upload_id, filename=job.get("filename"))
        if job["status"] == "complete" and job.get("result"):
            return job["result"]

        chunk_paths = [job["directory"] / f"chunk-{index:06d}.part" for index in range(job["totalChunks"])]
        self.upload_registry.update(job, "merging", 22, "正在合并分块并计算文件校验值")
        try:
            source_path, source_fingerprint = self._ensure_source_pdf(
                job, chunk_paths, cancellation_check=cancellation_check,
            )
        except HTTPException as error:
            self.upload_registry.update(job, "failed", 22, str(error.detail))
            raise

        content_import_id = f"pdf-{source_fingerprint[:12]}"
        if existing := self.store.find_completed_import(content_import_id, exclude_upload_id=upload_id):
            self.upload_registry.update(job, "duplicate", 22, f"内容与已有教材重复：{existing['filename']}")
            shutil.rmtree(job["directory"], ignore_errors=True)
            self.upload_registry.uploads.pop(upload_id, None)
            log_event("upload.duplicate.rejected", upload_id=upload_id, duplicate_of=existing["uploadId"], filename=job.get("filename"))
            raise HTTPException(
                status_code=409,
                detail=f"这本教材已存在（{existing['filename']}），请在教材库中打开，或删除后再重新上传。",
            )

        self.upload_registry.update(job, "validating", 28, "文件合并完成，正在读取 PDF 页数")
        try:
            self.upload_registry.validate_pdf_envelope(source_path)
            try:
                page_count = self.ocr_runtime.page_count(source_path)
            except Exception:
                page_count = len(PdfReader(str(source_path)).pages)
            if page_count == 0:
                raise ValueError("PDF 没有页面")
        except Exception as error:
            self.upload_registry.update(job, "failed", 28, f"PDF 校验失败：{error}")
            log_event(
                "upload.processing.failed",
                level=40, upload_id=upload_id, stage="pdf-validation",
                error_type=type(error).__name__, error=str(error)[:300], exc_info=True,
            )
            raise HTTPException(status_code=422, detail=f"PDF 无法解析：{error}") from error

        self.upload_registry.update(job, "splitting", 35, f"校验完成，共 {page_count} 页；正在规划处理批次")
        self._check_cancel(cancellation_check)
        processable_page_count = min(page_count, MAX_FULL_PAPER_PAGES)
        batches = [
            {
                "id": f"batch-{idx:03d}",
                "startPage": start + 1,
                "endPage": (end := min(start + PDF_BATCH_PAGES, processable_page_count)),
                "pageCount": end - start,
                "status": "processed" if idx == 1 else "queued",
            }
            for idx, start in enumerate(range(0, processable_page_count, PDF_BATCH_PAGES), start=1)
        ]
        self.upload_registry.update(job, "splitting", 50, f"已规划 {len(batches)} 个批次；无需复制整本 PDF")
        for chunk_path in chunk_paths:
            chunk_path.unlink(missing_ok=True)

        first_batch = batches[0]
        preview_pages = first_batch["pageCount"]
        self.upload_registry.update(job, "ocr", 55, f"正在按页面特征识别首批 {preview_pages} 页；整本 {page_count} 页无需等待")
        asset_dir = job["directory"] / "assets" / first_batch["id"]
        lesson_source, ocr_run = self._resolve_ocr_source(
            runtime=self.ocr_runtime,
            source_text=job.get("sourceText", ""),
            source_path=source_path,
            start_page=0,
            end_page=preview_pages - 1,
            asset_dir=asset_dir,
            asset_url_prefix=f"/api/uploads/{upload_id}/assets/{first_batch['id']}",
            cache_dir=job["directory"] / "ocr-cache",
            content_hash=source_fingerprint,
        )
        detection = classify_material(job["filename"], lesson_source) if auto_detect else None
        if detection and detection["kind"] != "paper":
            job["importId"] = content_import_id
            job["sourceText"] = lesson_source
            job["result"] = material_preview(job, lesson_source, ocr_run, detection, page_count)
            job["result"]["sourceFingerprint"] = source_fingerprint
            job["completedAt"] = time.time()
            self.upload_registry.update(job, "complete", 100, "教材原件与首批预览已保存，选择页码范围即可自动制作教程")
            return job["result"]
        self._check_cancel(cancellation_check)
        self.upload_registry.update(job, "generating", 88, "首批内容已提取，正在按题号拆分并生成课程")
        exam_ir = build_exam_ir(
            lesson_source,
            asset_dir=asset_dir,
            batch_id=first_batch["id"],
            start_page=first_batch["startPage"],
            end_page=first_batch["endPage"],
            provider=str(ocr_run.get("provider") or "unknown"),
        )
        question_irs = [q.as_dict() for q in exam_ir.questions[:first_batch_question_limit]]
        question_sources = limited_question_sources(lesson_source, first_batch_question_limit, asset_dir=asset_dir)
        quality_report = build_import_quality_report(
            [{
                "id": first_batch["id"],
                "startPage": first_batch["startPage"],
                "endPage": first_batch["endPage"],
                "source": lesson_source,
                "blocks": split_question_sources(lesson_source, asset_dir=asset_dir),
            }],
            total_pages=page_count,
        )
        quality_report["scope"] = "preview"
        write_staged_prompt_artifact(asset_dir, question_sources)
        ocr_run["sourceArtifactUrl"] = f"/api/uploads/{upload_id}/artifacts/{first_batch['id']}/source.md"
        ocr_run["promptArtifactUrl"] = f"/api/uploads/{upload_id}/artifacts/{first_batch['id']}/model-prompt.md"
        payloads, guide_cards_list, model_runs, review_runs = process_question_sources(
            question_irs or question_sources,
            first_batch,
            ocr_run,
            asset_dir,
            job,
            self.upload_registry.update,
            run_id=None,
        )
        self._check_cancel(cancellation_check)
        payload = payloads[0]
        question_keys = [item["question"]["sourceQuestionKey"] for item in payloads]
        result = {
            "uploadId": upload_id,
            "importId": content_import_id,
            "sourceFingerprint": source_fingerprint,
            **({"materialKind": detection["kind"], "detectionReason": detection["reason"]} if detection else {}),
            "filename": job["filename"],
            "contentType": "application/pdf",
            "size": job["size"],
            "stored": True,
            "temporary": True,
            "modelRun": model_runs[0],
            "modelRuns": model_runs,
            "ocrRun": ocr_run,
            "reviewRun": review_runs[0],
            "reviewRuns": review_runs,
            "stages": [
                {"id": "upload", "label": "分块上传", "status": "done"},
                {"id": "merge", "label": "PDF 合并与校验", "status": "done"},
                {"id": "split", "label": "按页规划批次", "status": "done"},
                {"id": "ocr", "label": f"首批 {preview_pages} 页自适应 OCR", "status": "done"},
                {"id": "guides", "label": "结构化与引导卡", "status": "done"},
            ],
            "extraction": {
                "chapter": payload["question"]["chapter"],
                "knowledgePoint": payload["question"]["knowledgePoint"],
                "questionCount": len(payloads),
                "questionLimit": first_batch_question_limit,
                "formulaCount": sum(block.count("$") // 2 for _, block, _ in question_sources),
                "guideCardCount": sum(len(cards) for cards in guide_cards_list),
                "pageCount": page_count,
                "processablePageCount": processable_page_count,
                "pageLimit": MAX_FULL_PAPER_PAGES,
                "truncated": page_count > processable_page_count,
                "batchCount": len(batches),
                "confidence": 0.96,
                "mode": f"model-from-{ocr_run['provider']}" if lesson_source else "demo-seed-no-ocr",
            },
            "batches": batches,
            "examIRByBatch": {first_batch["id"]: exam_ir.as_dict()},
            "questionIRsByBatch": {first_batch["id"]: question_irs},
            "qualityReport": quality_report,
            "questionPayload": payload,
            "questionPayloads": payloads,
            "batchQuestionKeys": {first_batch["id"]: question_keys},
        }
        job["batchPayloads"] = dict(zip(question_keys, payloads))
        job["batchGuideCards"] = dict(zip(question_keys, guide_cards_list))
        job["batchQuestionKeys"] = {first_batch["id"]: question_keys}
        job["result"] = result
        job["completedAt"] = time.time()
        self._persist_lessons(upload_id, payloads, guide_cards_list)
        self.upload_registry.update(job, "complete", 100, f"首批 {preview_pages} 页已拆分为 {len(payloads)} 道题，其余批次可按需处理")
        log_event(
            "upload.processing.completed",
            upload_id=upload_id, page_count=page_count, batch_count=len(batches),
            question_count=len(payloads), ocr_provider=ocr_run.get("provider"),
        )
        return result


__all__ = [
    "MAX_FULL_PAPER_PAGES",
    "MAX_FULL_PAPER_QUESTIONS",
    "PDF_BATCH_PAGES",
    "SYSTEMIC_FAILURE_HALT_THRESHOLD",
    "TextbookProcessingService",
    "_bounded_env_int",
    "_classify_http_status",
    "_systemic_failure_signal",
    "_textual_http_status",
    "resolve_routed_ocr_source",
]
