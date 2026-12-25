"""Batch OCR loading, full-paper circuit-breaking loop, and batch generation."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from fastapi import HTTPException

from application.job_worker import JobCancelled
from application.services.lesson_generation import write_staged_prompt_artifact
from application.services.question_processing import process_question_sources
from application.services.textbook_base import (
    MAX_FULL_PAPER_PAGES,
    MAX_FULL_PAPER_QUESTIONS,
    PDF_BATCH_PAGES,
    SYSTEMIC_FAILURE_HALT_THRESHOLD,
    TextbookProcessingBase,
    _systemic_failure_signal,
)
from domain.questions.exam_ir import build_exam_ir
from domain.questions.quality import build_import_quality_report
from domain.questions.source import (
    MARKDOWN_IMAGE_PATTERN,
    MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
    MAX_QUESTIONS_PER_BATCH,
    looks_like_multi_question_document,
    split_question_sources,
)
from infrastructure.files.file_storage import FileStorageError
from observability import log_event
from run_audit import build_run_config


class TextbookBatchPipelineMixin(TextbookProcessingBase):
    """Merge PDFs, load routed OCR sources, and orchestrate full-paper batches."""

    def _ensure_source_pdf(
        self, job: dict[str, Any], chunk_paths: list[Any], *, cancellation_check: Any = None,
    ) -> tuple[Any, str]:
        """Return a durable merged PDF and its fingerprint."""
        source_path = job["directory"] / "source.pdf"
        assets = self._file_assets()
        if assets:
            try:
                assets.restore_upload_file(job["uploadId"], source_path)
            except FileNotFoundError:
                pass
            except FileStorageError as error:
                raise HTTPException(status_code=503, detail=f"教材原件暂不可恢复：{error}") from error
        if source_path.is_file() and source_path.stat().st_size == job["size"]:
            fingerprint = self._sha256_file(source_path, cancellation_check=cancellation_check)
            if assets:
                assets.persist_upload_file(job["uploadId"], source_path, content_type="application/pdf")
            return source_path, fingerprint

        if assets:
            for chunk_path in chunk_paths:
                try:
                    assets.restore_upload_file(job["uploadId"], chunk_path)
                except FileNotFoundError:
                    continue
                except FileStorageError as error:
                    raise HTTPException(status_code=503, detail=f"PDF 分块暂不可恢复：{error}") from error

        missing = [index for index, path in enumerate(chunk_paths) if not path.exists()]
        if missing:
            raise HTTPException(status_code=409, detail=f"仍缺少 {len(missing)} 个分块，且没有可恢复的已合并 PDF")

        partial_path = source_path.with_suffix(".pdf.partial")
        digest = hashlib.sha256()
        written = 0
        try:
            with partial_path.open("wb") as merged:
                for chunk_path in chunk_paths:
                    self._check_cancel(cancellation_check)
                    with chunk_path.open("rb") as chunk:
                        while block := chunk.read(1024 * 1024):
                            merged.write(block)
                            digest.update(block)
                            written += len(block)
            if written != job["size"]:
                raise HTTPException(status_code=400, detail="合并后的 PDF 大小校验失败")
            os.replace(partial_path, source_path)
            if assets:
                assets.persist_upload_file(job["uploadId"], source_path, content_type="application/pdf")
        except Exception:
            partial_path.unlink(missing_ok=True)
            raise
        return source_path, digest.hexdigest()

    def _load_batch_sources(
        self,
        *,
        upload_id: str,
        job: dict[str, Any],
        batch: dict[str, Any],
        result: dict[str, Any],
        refresh_ocr: bool = False,
        question_limit: int = MAX_QUESTIONS_PER_BATCH,
        exclude_question_numbers: set[str] | None = None,
    ) -> tuple[str, dict[str, Any], Any, list[tuple[str, str, list[str]]]]:
        """读取批次 OCR 来源，并切成稳定题块。"""
        source_path = job["directory"] / "source.pdf"
        if assets := self._file_assets():
            try:
                assets.restore_upload_file(upload_id, source_path)
            except FileNotFoundError as error:
                raise HTTPException(status_code=409, detail="教材原 PDF 不可恢复，请重新上传") from error
            except FileStorageError as error:
                raise HTTPException(status_code=503, detail=f"教材原 PDF 暂不可恢复：{error}") from error
        if not source_path.is_file():
            raise HTTPException(status_code=409, detail="教材原 PDF 不可用，请重新上传")
        start_page = batch["startPage"] - 1
        end_page = batch["endPage"] - 1
        ocr_start_page = max(0, start_page - 1)
        asset_dir = job["directory"] / "assets" / batch["id"]
        content_hash = result.get("sourceFingerprint") or self._sha256_file(source_path)
        lesson_source, ocr_run = self._resolve_ocr_source(
            runtime=self.ocr_runtime,
            source_text="",
            source_path=source_path,
            start_page=ocr_start_page,
            end_page=end_page,
            asset_dir=asset_dir,
            asset_url_prefix=f"/api/uploads/{upload_id}/assets/{batch['id']}",
            cache_dir=job["directory"] / "ocr-cache",
            content_hash=content_hash,
            refresh=refresh_ocr,
        )
        context_note = (
            f"\n\n[页码说明：识别内容来自第 {ocr_start_page + 1}-{end_page + 1} 页；"
            f"目标批次为第 {start_page + 1}-{end_page + 1} 页。前一页只用于补齐跨页题干。]\n"
        )
        exam_ir = build_exam_ir(
            lesson_source,
            asset_dir=asset_dir,
            batch_id=batch["id"],
            start_page=ocr_start_page + 1,
            end_page=end_page + 1,
            provider=str(ocr_run.get("provider") or "unknown"),
        )
        exam_ir_dict = exam_ir.as_dict()
        result.setdefault("examIRByBatch", {})[batch["id"]] = exam_ir_dict
        result.setdefault("questionIRsByBatch", {})[batch["id"]] = [
            q.as_dict() for q in exam_ir.questions[:question_limit]
        ]
        blocks = split_question_sources(lesson_source, asset_dir=asset_dir)
        if not blocks and looks_like_multi_question_document(lesson_source):
            raise HTTPException(
                status_code=422,
                detail="OCR 题号切分失败：检测到多个题目候选，已阻止整页作为一道题生成，请刷新 OCR 后重试",
            )
        question_sources = [
            (q["number"], q["sourceText"], list(q["visualAssetIds"]))
            for q in exam_ir_dict["questions"][:question_limit]
        ]
        excluded = {str(n).strip() for n in (exclude_question_numbers or set()) if str(n).strip()}
        if excluded:
            question_sources = [item for item in question_sources if item[0] not in excluded]
            result["questionIRsByBatch"][batch["id"]] = [
                item for item in result["questionIRsByBatch"][batch["id"]]
                if str(item.get("number") or "") not in excluded
            ]
        if not blocks or not question_sources:
            question_sources = [("", context_note + lesson_source, MARKDOWN_IMAGE_PATTERN.findall(lesson_source))]
        write_staged_prompt_artifact(asset_dir, question_sources)
        ocr_run["sourceArtifactUrl"] = f"/api/uploads/{upload_id}/artifacts/{batch['id']}/source.md"
        ocr_run["promptArtifactUrl"] = f"/api/uploads/{upload_id}/artifacts/{batch['id']}/model-prompt.md"
        return lesson_source, ocr_run, asset_dir, question_sources

    def generate_full_paper(
        self, upload_id: str, *, cancellation_check: Any = None, max_questions: int | None = None,
    ) -> dict[str, Any]:
        """Process every planned batch after the five-question preview."""
        job, result = self._require_completed_job(upload_id)
        quality_report = self._build_full_paper_quality_report(
            upload_id, job, result, cancellation_check=cancellation_check,
        )
        self._reconcile_batch_question_keys(job, result)
        try:
            requested_limit = int(max_questions or MAX_FULL_PAPER_QUESTIONS)
        except (TypeError, ValueError):
            requested_limit = MAX_FULL_PAPER_QUESTIONS
        limit = max(1, min(requested_limit, MAX_FULL_PAPER_QUESTIONS))
        max_batches = (MAX_FULL_PAPER_PAGES + PDF_BATCH_PAGES - 1) // PDF_BATCH_PAGES
        batches = result.get("batches", [])[:max_batches]
        summary: dict[str, Any] = {
            "totalBatches": len(batches),
            "processedBatches": 0,
            "succeededBatches": 0,
            "failedBatches": 0,
            "quarantinedQuestions": 0,
            "skippedBatches": 0,
            "questionCount": 0,
            "questionLimit": limit,
            "limitReached": False,
            "batches": [],
            "qualityReport": quality_report,
            "blockedByQualityReport": not quality_report["readyForFullPaper"],
            "haltedEarly": False,
            "haltReason": None,
        }
        result["fullPaper"] = summary
        self.upload_registry.update(job, "complete", 100, "整套试卷任务已开始，正在逐批处理")
        if not quality_report["readyForFullPaper"]:
            result["fullPaper"] = summary
            self.upload_registry.update(job, "complete", 100, "导入质量报告未通过，已暂停整本生成")
            payloads = self._ordered_batch_payloads(job, result, limit=limit)
            return {
                "summary": summary,
                "questionPayload": payloads[0] if payloads else None,
                "questionPayloads": payloads,
                "batches": result.get("batches", []),
            }

        consecutive_systemic_failures = 0

        def _register_batch_failure(error: BaseException) -> None:
            nonlocal consecutive_systemic_failures
            signal = _systemic_failure_signal(error)
            consecutive_systemic_failures = consecutive_systemic_failures + 1 if signal else 0
            if signal and consecutive_systemic_failures >= SYSTEMIC_FAILURE_HALT_THRESHOLD:
                summary["haltedEarly"] = True
                summary["haltReason"] = signal[1]

        for index, batch_snapshot in enumerate(batches):
            self._check_cancel(cancellation_check)
            job = self.upload_registry.get(upload_id)
            result = job.get("result") or result
            self._reconcile_batch_question_keys(job, result)
            batch_id = batch_snapshot["id"]
            batch = next((item for item in result.get("batches", []) if item.get("id") == batch_id), batch_snapshot)
            current_payloads = self._ordered_batch_payloads(job, result, limit=limit)
            if len(current_payloads) >= limit:
                summary["limitReached"] = True
                break
            keys = job.setdefault("batchQuestionKeys", {}).get(batch_id) or result.setdefault("batchQuestionKeys", {}).get(batch_id, [])
            payload_store = job.setdefault("batchPayloads", {})
            existing = [item for key in keys if (item := payload_store.get(key))]
            already_full = bool(batch.get("fullPaperProcessed"))
            batch_question_limit = min(MAX_FULL_PAPER_QUESTIONS_PER_BATCH, limit)
            if existing and (already_full or (batch.get("status") == "processed" and len(existing) >= batch_question_limit)):
                consecutive_systemic_failures = 0
                summary["skippedBatches"] += 1
                summary["processedBatches"] += 1
                quarantined = sum(bool(item.get("qualityRecovery", {}).get("quarantined")) for item in existing)
                if already_full:
                    summary["quarantinedQuestions"] += quarantined
                else:
                    batch["fullPaperProcessed"] = True
                summary["batches"].append({
                    "id": batch_id, "status": "skipped", "questionCount": len(existing), "quarantinedQuestions": quarantined,
                })
                summary["questionCount"] = len(self._ordered_batch_payloads(job, result, limit=limit))
                result["fullPaper"] = summary
                self.upload_registry.update(
                    job, "complete", round((index + 1) / max(1, len(batches)) * 100),
                    f"整套试卷已处理 {index + 1}/{len(batches)} 个批次",
                )
                continue
            try:
                remaining = limit - len(current_payloads)
                current_batch_keys = set(job.setdefault("batchQuestionKeys", {}).get(batch_id, []))
                prior_payloads = [
                    item for item in current_payloads
                    if item.get("question", {}).get("sourceQuestionKey") not in current_batch_keys
                ]
                generated = self.process_batch(
                    upload_id,
                    batch_id,
                    force=True,
                    persist=True,
                    cancellation_check=cancellation_check,
                    question_limit=min(MAX_FULL_PAPER_QUESTIONS_PER_BATCH, remaining),
                    exclude_question_numbers=self._question_numbers(prior_payloads),
                )
                generated_payloads = generated.get("questionPayloads") or []
                quarantined = sum(bool(item.get("qualityRecovery", {}).get("quarantined")) for item in generated_payloads)
                consecutive_systemic_failures = 0
                summary["succeededBatches"] += 1
                summary["processedBatches"] += 1
                summary["quarantinedQuestions"] += quarantined
                batch["fullPaperProcessed"] = True
                summary["batches"].append({
                    "id": batch_id, "status": "succeeded", "questionCount": len(generated_payloads), "quarantinedQuestions": quarantined,
                })
            except JobCancelled:
                raise
            except Exception as error:
                summary["failedBatches"] += 1
                summary["processedBatches"] += 1
                err_msg = str(error.detail) if isinstance(error, HTTPException) else str(error)[:500]
                summary["batches"].append({
                    "id": batch_id, "status": "failed", "error": err_msg, "questionCount": 0, "quarantinedQuestions": 0,
                })
                _register_batch_failure(error)
            job = self.upload_registry.get(upload_id)
            result = job.get("result") or result
            self._reconcile_batch_question_keys(job, result)
            summary["questionCount"] = len(self._ordered_batch_payloads(job, result, limit=limit))
            result["fullPaper"] = summary
            pct = round((index + 1) / max(1, len(batches)) * 100)
            if summary["haltedEarly"]:
                self.upload_registry.update(job, "complete", pct, f"整套试卷检测到连续系统性失败，已暂停剩余批次：{summary['haltReason']}")
                break
            self.upload_registry.update(job, "complete", pct, f"整套试卷已处理 {index + 1}/{len(batches)} 个批次")
        payloads = self._ordered_batch_payloads(job, result, limit=limit)
        if payloads:
            result["questionPayload"] = payloads[0]
            result["questionPayloads"] = payloads
            result.setdefault("extraction", {})["questionCount"] = len(payloads)
        summary["questionCount"] = len(payloads)
        result["fullPaper"] = summary
        self.upload_registry.update(job, "complete", 100, f"整套试卷完成，共 {len(payloads)} 道题")
        return {
            "summary": summary,
            "questionPayload": result.get("questionPayload"),
            "questionPayloads": payloads,
            "batches": result.get("batches", []),
        }

    def _build_full_paper_quality_report(
        self, upload_id: str, job: dict[str, Any], result: dict[str, Any], *, cancellation_check: Any = None,
    ) -> dict[str, Any]:
        """在整本模型调用前读取各批次 OCR，生成一次确定性的质量报告。"""
        if "directory" not in job:
            report = dict(result.get("qualityReport") or {
                "status": "ready",
                "readyForFullPaper": True,
                "totalPages": int((result.get("extraction") or {}).get("pageCount") or 0),
                "expectedQuestionCount": len(result.get("questionPayloads") or []),
                "detectedQuestionNumbers": [],
                "questionRange": "—",
                "duplicateQuestionNumbers": [],
                "missingQuestionNumbers": [],
                "unidentifiedPages": [],
                "imageAttributionConflicts": [],
                "imageAttributionAudit": [],
                "warnings": [],
                "blockers": [],
                "checkedBatchCount": len(result.get("batches") or []),
            })
            report["scope"] = "full-paper"
            result["qualityReport"] = report
            return report
        reports: list[dict[str, Any]] = []
        for batch in result.get("batches") or []:
            self._check_cancel(cancellation_check)
            source, _ocr_run, asset_dir, _qs = self._load_batch_sources(
                upload_id=upload_id, job=job, batch=batch, result=result, question_limit=MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
            )
            attribution_audit: list[dict[str, Any]] = []
            reports.append({
                "id": batch["id"],
                "startPage": batch["startPage"],
                "endPage": batch["endPage"],
                "source": source,
                "blocks": split_question_sources(source, asset_dir=asset_dir, attribution_audit=attribution_audit),
                "imageAttributionAudit": attribution_audit,
            })
        report = build_import_quality_report(reports, total_pages=int((result.get("extraction") or {}).get("pageCount") or 0))
        report["scope"] = "full-paper"
        result["qualityReport"] = report
        self.upload_registry.update(job, "complete", 100, "导入质量报告已生成，准备整本生成")
        return report

    def process_batch(
        self,
        upload_id: str,
        batch_id: str,
        force: bool = False,
        *,
        persist: bool = True,
        refresh_ocr: bool = False,
        run_id: str | None = None,
        cancellation_check: Any = None,
        question_limit: int = MAX_QUESTIONS_PER_BATCH,
        exclude_question_numbers: set[str] | None = None,
    ) -> dict[str, Any]:
        """OCR 一个页范围，并可选择是否立即保存生成练习。"""
        job, result = self._require_completed_job(upload_id)
        self._check_cancel(cancellation_check)
        log_event("upload.batch.started", upload_id=upload_id, batch_id=batch_id, force=force)
        self._reconcile_batch_question_keys(job, result)

        batch = next((item for item in result.get("batches", []) if item["id"] == batch_id), None)
        if not batch:
            raise HTTPException(status_code=404, detail="没有找到这个教材批次")
        if force:
            batch["fullPaperProcessed"] = False

        batch_question_keys = job.setdefault("batchQuestionKeys", {}).get(batch_id, [])
        stored_payloads = [job.setdefault("batchPayloads", {})[k] for k in batch_question_keys if k in job["batchPayloads"]]
        if stored_payloads and not force:
            return {
                "batch": batch,
                "questionPayload": stored_payloads[0],
                "questionPayloads": stored_payloads,
                "ocrRun": result["ocrRun"],
                "modelRun": stored_payloads[0]["modelRun"],
            }

        with self._lock_processing(job, batch_id, "这个批次正在处理中"):
            operation = "batch_regenerate" if force else "initial_batch"
            own_run = run_id is None
            run = self.audit.start(
                operation, "batch", upload_id=upload_id,
                config=build_run_config(
                    ocr_run={"provider": self.ocr_runtime.selection.provider, "fallback": False},
                    operation_details={"force": force, "refreshOcr": refresh_ocr},
                ),
                run_id=run_id,
            ) if own_run else self.store.get_run_snapshot(run_id)
            active_run_id = (run or {}).get("runId") or run_id
            try:
                _source, ocr_run, asset_dir, question_sources = self._load_batch_sources(
                    upload_id=upload_id, job=job, batch=batch, result=result,
                    refresh_ocr=refresh_ocr, question_limit=question_limit,
                    exclude_question_numbers=exclude_question_numbers,
                )
                self._check_cancel(cancellation_check)
                payloads, guide_cards_list, model_runs, review_runs = process_question_sources(
                    result.get("questionIRsByBatch", {}).get(batch_id) or question_sources,
                    batch, ocr_run, asset_dir, job, self.upload_registry.update, active_run_id,
                )
                self._check_cancel(cancellation_check)
                payload = payloads[0]
                question_keys = [item["question"]["sourceQuestionKey"] for item in payloads]
                response_batch = {**batch, "status": "processed"}
                revisions: list[dict[str, Any]] = []
                if persist:
                    batch["status"] = "processed"
                    revisions = self._persist_lessons(
                        upload_id, payloads, guide_cards_list,
                        run_id=active_run_id, operation=operation, replace_keys=batch_question_keys,
                    )
                    for old_key in list(job.setdefault("batchQuestionKeys", {}).get(batch_id, [])):
                        job["batchPayloads"].pop(old_key, None)
                        job.setdefault("batchGuideCards", {}).pop(old_key, None)
                    for key, item, cards in zip(question_keys, payloads, guide_cards_list):
                        job["batchPayloads"][key] = item
                        job.setdefault("batchGuideCards", {})[key] = cards
                    job.setdefault("batchQuestionKeys", {})[batch_id] = question_keys
                    result.setdefault("batchQuestionKeys", {})[batch_id] = question_keys
                    result["questionPayloads"] = self._ordered_batch_payloads(job, result)
                    result["questionPayload"] = result["questionPayloads"][0]
                    result["extraction"]["questionCount"] = len(result["questionPayloads"])
                    result["extraction"]["guideCardCount"] = sum(len(c) for c in job.get("batchGuideCards", {}).values())
                self.upload_registry.update(
                    job, "complete", 100,
                    f"批次 {batch['startPage']}-{batch['endPage']} 页已更新 {len(payloads)} 道题"
                    if persist else f"批次 {batch['startPage']}-{batch['endPage']} 页已生成审核新版",
                )
                log_event(
                    "upload.batch.completed",
                    upload_id=upload_id, batch_id=batch_id, run_id=active_run_id,
                    question_count=len(payloads), ocr_provider=ocr_run.get("provider"),
                )
                if own_run and active_run_id:
                    run = self.audit.finish(active_run_id, result={
                        "batchId": batch_id, "questionCount": len(payloads),
                        "modelRun": model_runs[0], "reviewRun": review_runs[0], "ocrRun": ocr_run,
                    })
                return {
                    "batch": response_batch,
                    "questionPayload": payload,
                    "questionPayloads": payloads,
                    "guideCards": guide_cards_list,
                    "ocrRun": ocr_run,
                    "modelRun": model_runs[0],
                    "modelRuns": model_runs,
                    "reviewRun": review_runs[0],
                    "reviewRuns": review_runs,
                    "run": run or self.store.get_run_snapshot(active_run_id),
                    "revisions": revisions,
                }
            except HTTPException as error:
                if own_run and active_run_id:
                    self.audit.fail(active_run_id, error, stage="batch")
                if persist:
                    self._record_batch_failure(job, batch, batch_id, str(error.detail), error)
                raise
            except Exception as error:
                if own_run and active_run_id:
                    self.audit.fail(active_run_id, error, stage="batch")
                if persist:
                    self._record_batch_failure(job, batch, batch_id, str(error), error)
                raise HTTPException(status_code=422, detail=f"批次处理失败：{error}") from error
