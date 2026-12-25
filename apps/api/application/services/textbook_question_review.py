"""Per-question regeneration, stage reruns, manual field editing, and revision rollback."""

from __future__ import annotations

import copy
import uuid
from typing import Any

from fastapi import HTTPException

from application.services.lesson_generation import (
    generate_lesson,
    generate_question_from_ir,
)
from application.services.question_processing import (
    _attach_question_ir_provenance,
    _generate_validated_question,
)
from application.services.staged_question_generation import normalize_stage
from application.services.textbook_batch_pipeline import TextbookBatchPipelineMixin
from domain.contracts.lesson import lesson_document_from_payload
from domain.questions.pipeline import apply_question_quality_gate
from domain.questions.source import MAX_FULL_PAPER_QUESTIONS_PER_BATCH, question_key
from observability import log_event
from run_audit import build_run_config


class TextbookQuestionReviewMixin(TextbookBatchPipelineMixin):
    """Single-question repair, review queue inspection, editing, and revision activation."""

    def regenerate_question(self, upload_id: str, source_question_key: str, *, refresh_ocr: bool = False) -> dict[str, Any]:
        """只重新生成一题，并保留同批次其它题目的快照。"""
        job, result, _old_payload, batch_id, batch = self._require_question_target(
            upload_id, source_question_key, missing_detail="没有找到要修复的题目",
        )
        assert batch is not None and batch_id is not None
        with self._lock_processing(job, f"question:{source_question_key}", "这个题目正在修复中"):
            operation = "question_reocr" if refresh_ocr else "question_repair"
            run = self.audit.start(
                operation, "question", upload_id=upload_id, question_key=source_question_key,
                config=build_run_config(
                    ocr_run={"provider": self.ocr_runtime.selection.provider, "fallback": False},
                    operation_details={"refreshOcr": refresh_ocr},
                ),
            )
            run_id = run["runId"]
            try:
                _source, ocr_run, asset_dir, question_sources = self._load_batch_sources(
                    upload_id=upload_id, job=job, batch=batch, result=result,
                    refresh_ocr=refresh_ocr, question_limit=MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
                )
                target = next(
                    ((i, n, blk, imgs) for i, (n, blk, imgs) in enumerate(question_sources) if question_key(batch_id, n, i) == source_question_key),
                    None,
                )
                if target is None:
                    raise HTTPException(status_code=409, detail="OCR 结果中已找不到这道题，请刷新 OCR 后重试")
                target_index, target_number, target_block, target_images = target
                payload, guide_cards, model_run, review_run = _generate_validated_question(
                    number=target_number, block=target_block, images=target_images, index=target_index,
                    batch=batch, ocr_run=ocr_run, asset_dir=asset_dir, run_id=run_id,
                )
                payload["question"]["sourceQuestionKey"] = source_question_key
                revisions = self._persist_lessons(upload_id, [payload], [guide_cards], run_id=run_id, operation=operation)
                revision = revisions[0] if revisions else None
                self._sync_question_snapshot(job, result, source_question_key, payload, guide_cards)
                self.upload_registry.update(job, "complete", 100, f"已修复题目 {source_question_key}")
                log_event(
                    "upload.question.regenerated",
                    upload_id=upload_id, source_question_key=source_question_key, batch_id=batch_id,
                    run_id=run_id, refresh_ocr=refresh_ocr, ocr_provider=ocr_run.get("provider"),
                )
                run = self.audit.finish(run_id, result={
                    "revisionId": revision["revisionId"] if revision else None,
                    "modelRun": model_run, "reviewRun": review_run, "ocrRun": ocr_run,
                })
                return {
                    "batch": batch, "questionPayload": payload, "guideCards": guide_cards,
                    "ocrRun": ocr_run, "modelRun": model_run, "reviewRun": review_run,
                    "regeneration": {"scope": "question", "operation": operation, "refreshOcr": refresh_ocr},
                    "run": run, "revision": revision,
                }
            except HTTPException as error:
                self.audit.fail(run_id, error, stage="question")
                raise
            except Exception as error:
                self.audit.fail(run_id, error, stage="question")
                log_event(
                    "upload.question.regeneration.failed",
                    level=40, upload_id=upload_id, source_question_key=source_question_key,
                    error_type=type(error).__name__, error=str(error)[:300], exc_info=True,
                )
                raise HTTPException(status_code=422, detail=f"题目修复失败：{error}") from error

    def review_queue(self, upload_id: str, source_question_key: str) -> dict[str, Any]:
        """返回单题审核所需的来源证据、问题和阶段运行摘要。"""
        job = self.upload_registry.get(upload_id)
        payloads = job.get("batchPayloads") or {
            str(item.get("question", {}).get("sourceQuestionKey")): item
            for item in (job.get("result") or {}).get("questionPayloads", [])
            if isinstance(item, dict) and item.get("question", {}).get("sourceQuestionKey")
        }
        payload = payloads.get(source_question_key)
        if not payload:
            raise HTTPException(status_code=404, detail="没有找到要审核的题目")
        question = payload.get("question", {})
        provenance = question.get("sourceProvenance") or {
            "sourceQuestionKey": source_question_key,
            "sourceOrigin": "legacy-payload",
        }
        issues: list[dict[str, Any]] = []
        quality = payload.get("quality") or {}
        if isinstance(quality, dict):
            issues.extend({"code": "QUALITY_GATE", "message": str(e)} for e in quality.get("errors", []))
        if isinstance(provenance, dict):
            issues.extend({"code": str(w), "message": str(w)} for w in provenance.get("warnings", []))
        verification = question.get("verification") or {}
        if verification.get("status") != "verified":
            issues.append({"code": "ANSWER_NOT_VERIFIED", "message": "答案尚未通过独立核验"})
        if isinstance(verification.get("conflicts"), list):
            issues.extend({"code": "ANSWER_CONFLICT", "message": str(item)} for item in verification["conflicts"])
        stages = (payload.get("modelRun") or {}).get("stages", [])
        return {
            "uploadId": upload_id,
            "sourceQuestionKey": source_question_key,
            "questionPayload": payload,
            "provenance": provenance,
            "issues": issues,
            "stageRuns": stages if isinstance(stages, list) else [],
            "currentRevisionId": job.get("batchCurrentRevisionIds", {}).get(source_question_key),
        }

    def rerun_stage(self, upload_id: str, source_question_key: str, stage: str) -> dict[str, Any]:
        """只重跑目标阶段和下游阶段；上游从已持久化阶段产物读取。"""
        target_stage = normalize_stage(stage)
        job = self.upload_registry.get(upload_id)
        result = job.get("result")
        old_payload = job.get("batchPayloads", {}).get(source_question_key)
        if job.get("status") != "complete" or not result or not old_payload:
            raise HTTPException(status_code=404, detail="没有找到可重跑的题目")
        batch_id = old_payload.get("question", {}).get("sourceBatchId")
        batch = next((item for item in result.get("batches", []) if item.get("id") == batch_id), None)
        if not batch:
            raise HTTPException(status_code=404, detail="没有找到题目所属批次")
        run = self.audit.start(
            "stage_rerun", "question", upload_id=upload_id, question_key=source_question_key,
            config=build_run_config(operation_details={"stage": target_stage}),
        )
        with self._lock_processing(job, f"stage:{source_question_key}:{target_stage}", "这个阶段正在重跑"):
            try:
                _source, ocr_run, asset_dir, question_sources = self._load_batch_sources(
                    upload_id=upload_id, job=job, batch=batch, result=result, question_limit=MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
                )
                target = next(
                    ((i, n, blk, imgs) for i, (n, blk, imgs) in enumerate(question_sources) if question_key(batch_id, n, i) == source_question_key),
                    None,
                )
                if target is None:
                    raise HTTPException(status_code=409, detail="OCR 结果中已找不到这道题")
                _index, number, block, images = target
                question_ir = next(
                    (item for item in result.get("questionIRsByBatch", {}).get(batch_id, [])
                     if isinstance(item, dict) and item.get("sourceQuestionKey") == source_question_key),
                    None,
                )
                gen_kwargs = {
                    "asset_dir": asset_dir, "target_stage": target_stage,
                    "prior_stage_artifacts": old_payload.get("stageArtifacts") or {},
                    "rerun_token": uuid.uuid4().hex,
                }
                payload, cards, model_run = (
                    generate_question_from_ir(question_ir, **gen_kwargs)
                    if question_ir is not None
                    else generate_lesson(block, **gen_kwargs)
                )
                payload["question"]["sourceQuestionKey"] = source_question_key
                payload["question"]["sourceBatchId"] = batch_id
                _attach_question_ir_provenance(
                    payload, number=number, block=block, images=images, batch=batch, ocr_run=ocr_run, asset_dir=asset_dir,
                )
                self._persist_lessons(upload_id, [payload], [cards], run_id=run["runId"], operation="stage_rerun")
                job.setdefault("batchPayloads", {})[source_question_key] = payload
                job.setdefault("batchGuideCards", {})[source_question_key] = cards
                self.upload_registry.update(job, "complete", 100, f"已重跑 {target_stage} 阶段")
                completed = self.audit.finish(run["runId"], result={"stage": target_stage, "modelRun": model_run})
                return {
                    "run": completed, "batch": batch, "questionPayload": payload, "guideCards": cards,
                    "modelRun": model_run, "reviewRun": None, "stage": target_stage,
                    "stages": model_run.get("stages", []),
                    "regeneration": {"scope": "stage", "operation": "stage_rerun", "stage": target_stage},
                }
            except HTTPException as error:
                self.audit.fail(run["runId"], error, stage=target_stage)
                raise
            except Exception as error:
                self.audit.fail(run["runId"], error, stage=target_stage)
                log_event(
                    "question.stage_rerun.failed",
                    level=40, upload_id=upload_id, question_key=source_question_key, stage=target_stage,
                    error_type=type(error).__name__, error=str(error)[:300], exc_info=True,
                )
                raise HTTPException(status_code=422, detail="阶段重跑失败，请稍后重试") from error

    def edit_question(
        self,
        upload_id: str,
        source_question_key: str,
        *,
        base_revision_id: str | None,
        question_patch: dict[str, Any],
        guide_cards_patch: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        """人工编辑题目内容字段（题干/选项/标准答案/引导卡文本）。"""
        job, result, old_payload, batch_id, batch = self._require_question_target(
            upload_id, source_question_key, missing_detail="没有找到要编辑的题目",
        )
        assert batch is not None and batch_id is not None

        current_revision_id = job.get("batchCurrentRevisionIds", {}).get(source_question_key)
        if (base_revision_id or None) != (current_revision_id or None):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "题目已被其他修改更新，请基于最新版本重新编辑",
                    "currentRevisionId": current_revision_id,
                    "questionPayload": old_payload,
                    "guideCards": job.get("batchGuideCards", {}).get(source_question_key) or [],
                },
            )

        unknown_fields = sorted(set(question_patch) - set(self._EDITABLE_QUESTION_FIELDS))
        if unknown_fields:
            raise HTTPException(status_code=422, detail=f"不支持编辑这些字段：{', '.join(unknown_fields)}")
        policy_fields = {f: question_patch.get(f) for f in ("objectiveType", "gateMode", "policyVersion")}
        supplied_policy = [f for f, v in policy_fields.items() if v is not None]
        if supplied_policy and len(supplied_policy) != 3:
            raise HTTPException(status_code=422, detail="objectiveType、gateMode、policyVersion 必须由老师同时明确选择")
        if supplied_policy:
            from domain.learning.mastery_policy import (
                GATE_MODES,
                OBJECTIVE_TYPES,
                resolve_policy,
            )

            objective = str(policy_fields["objectiveType"]).strip().lower()
            mode = str(policy_fields["gateMode"]).strip().lower()
            if objective not in OBJECTIVE_TYPES or mode not in GATE_MODES:
                raise HTTPException(status_code=422, detail="无效的学习目标或 gate 模式")
            try:
                policy = resolve_policy(objective, mode, policy_fields["policyVersion"])
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            if objective == "unknown" and mode != "legacy":
                raise HTTPException(status_code=422, detail="unknown 目标只能使用 legacy gate")
            if objective != "unknown" and mode == "legacy":
                raise HTTPException(status_code=422, detail="已明确目标不能退回 legacy gate")
            if policy_fields["policyVersion"] != policy.policy_version:
                raise HTTPException(status_code=422, detail="policyVersion 与目标策略不匹配")

        with self._lock_processing(job, f"question:{source_question_key}", "这个题目正在修复中"):
            run = self.audit.start(
                "question_manual_edit", "question", upload_id=upload_id, question_key=source_question_key,
                config=build_run_config(operation_details={"fields": sorted(question_patch)}),
            )
            run_id = run["runId"]
            try:
                _source, _ocr, _dir, question_sources = self._load_batch_sources(
                    upload_id=upload_id, job=job, batch=batch, result=result, question_limit=MAX_FULL_PAPER_QUESTIONS_PER_BATCH,
                )
                target = next(
                    ((blk, imgs) for i, (n, blk, imgs) in enumerate(question_sources) if question_key(batch_id, n, i) == source_question_key),
                    None,
                )
                if target is None:
                    raise HTTPException(status_code=409, detail="OCR 结果中已找不到这道题，无法重新校验质量门禁")
                source_block, source_images = target
                payload = copy.deepcopy(old_payload)
                for field in self._EDITABLE_QUESTION_FIELDS:
                    if field in question_patch:
                        payload["question"][field] = question_patch[field]
                guide_cards = (
                    copy.deepcopy(guide_cards_patch)
                    if guide_cards_patch is not None
                    else copy.deepcopy(job.get("batchGuideCards", {}).get(source_question_key) or [])
                )
                quality = apply_question_quality_gate(payload, source_block, source_images)
                if quality.get("status") != "ready":
                    raise HTTPException(
                        status_code=422,
                        detail={"message": "编辑后的题目未通过质量门禁，已拒绝保存", "errors": quality.get("errors", [])},
                    )
                revisions = self._persist_lessons(
                    upload_id, [payload], [guide_cards],
                    run_id=run_id, operation="question_manual_edit", revision_source="manual_edit",
                )
                revision = revisions[0] if revisions else None
                self._sync_question_snapshot(
                    job, result, source_question_key, payload, guide_cards,
                    revision_id=revision["revisionId"] if revision else current_revision_id,
                )
                self.upload_registry.update(job, "complete", 100, f"已人工编辑题目 {source_question_key}")
                log_event(
                    "upload.question.manual_edit.completed",
                    upload_id=upload_id, source_question_key=source_question_key,
                    batch_id=batch_id, run_id=run_id, fields=sorted(question_patch),
                )
                run = self.audit.finish(run_id, result={"revisionId": revision["revisionId"] if revision else None})
                return {
                    "run": run, "batch": batch, "questionPayload": payload, "guideCards": guide_cards,
                    "edit": {"scope": "question", "operation": "question_manual_edit", "fields": sorted(question_patch)},
                    "revision": revision,
                }
            except HTTPException as error:
                self.audit.fail(run_id, error, stage="question")
                raise
            except Exception as error:
                self.audit.fail(run_id, error, stage="question")
                log_event(
                    "upload.question.manual_edit.failed",
                    level=40, upload_id=upload_id, source_question_key=source_question_key,
                    error_type=type(error).__name__, error=str(error)[:300], exc_info=True,
                )
                raise HTTPException(status_code=422, detail=f"题目编辑失败：{error}") from error

    def activate_question_revision(self, upload_id: str, source_question_key: str, revision_id: str) -> dict[str, Any]:
        """把题目当前展示版本回滚/指向一条历史 revision，不追加新的 revision。"""
        job, result, _old_payload, _batch_id, _batch = self._require_question_target(
            upload_id, source_question_key, missing_detail="没有找到要回滚的题目", require_batch=False,
        )
        with self._lock_processing(job, f"question:{source_question_key}", "这个题目正在修复中"):
            run = self.audit.start(
                "question_revision_activate", "question", upload_id=upload_id, question_key=source_question_key,
                config=build_run_config(operation_details={"revisionId": revision_id}),
            )
            run_id = run["runId"]
            try:
                activated = self.store.activate_question_revision(
                    upload_id=upload_id, source_question_key=source_question_key, revision_id=revision_id,
                )
            except LookupError as error:
                self.audit.fail(run_id, error, stage="question")
                raise HTTPException(status_code=404, detail=str(error)) from error
            except Exception as error:
                self.audit.fail(run_id, error, stage="question")
                raise
            try:
                payload = activated["payload"]
                guide_cards = activated["guideCards"]
                batch_id = payload.get("question", {}).get("sourceBatchId")
                batch = next((item for item in result.get("batches", []) if item.get("id") == batch_id), None)
                self.store.save_lesson(lesson_document_from_payload(
                    payload, source_upload_id=upload_id, guide_cards=guide_cards, allow_policy_metadata=True,
                ))
                self._sync_question_snapshot(
                    job, result, source_question_key, payload, guide_cards, revision_id=activated["revisionId"],
                )
                self.upload_registry.update(
                    job, "complete", 100, f"已回滚题目 {source_question_key} 到第 {activated['revisionNumber']} 版",
                )
                log_event(
                    "upload.question.revision_activated",
                    upload_id=upload_id, source_question_key=source_question_key,
                    revision_id=revision_id, revision_number=activated["revisionNumber"], run_id=run_id,
                )
                run = self.audit.finish(run_id, result={
                    "activatedRevisionId": activated["revisionId"],
                    "revisionNumber": activated["revisionNumber"],
                })
                return {
                    "run": run, "batch": batch, "questionPayload": payload, "guideCards": guide_cards,
                    "activation": {
                        "scope": "question", "operation": "question_revision_activate",
                        "activatedRevisionId": activated["revisionId"],
                    },
                    "activatedRevision": activated,
                }
            except Exception as error:
                self.audit.fail(run_id, error, stage="question")
                raise HTTPException(status_code=422, detail=f"回滚题目版本失败：{error}") from error
