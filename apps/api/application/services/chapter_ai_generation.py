"""Asynchronous AI draft generation for first-generation chapter courses."""

from __future__ import annotations

import copy
import hashlib
import json
import time
from typing import Any

from application.job_worker import CancellableJobResult
from application.services.chapter_base import ChapterCourseBase, _safe_runtime_audit
from domain.chapters.quality import (
    ChapterDraftValidationError,
    build_quality_draft,
    draft_source_excerpt,
    quality_draft_schema,
)


class ChapterAiGenerationMixin(ChapterCourseBase):
    """Queue and execute source-constrained AI draft generation for chapter lessons."""

    def enqueue_ai_generation(
        self, chapter_id: str, *, expected_record_version: int,
        runtime_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue one AI draft against an immutable chapter and source revision snapshot."""
        if self.jobs is None:
            raise RuntimeError("章节 AI 生成任务队列未装配")
        chapter = self._require_chapter(chapter_id)
        self._require_version(chapter, expected_record_version)
        if chapter.get("publications") and chapter.get("currentLessonIds"):
            current_publication = next((item for item in chapter["publications"] if item.get("publicationId") == chapter.get("publicationId")), None)
            if current_publication and current_publication.get("sourceRevisionId") == chapter["sourceRevisions"][-1]["sourceRevisionId"]:
                raise ValueError("当前来源已有发布课程，请先创建来源修订")
        current = {item["lessonId"]: item for item in chapter.get("lessons", []) if item.get("lessonId") in chapter.get("currentLessonIds", [])}
        if any(item.get("status") not in {"in_review", "needs_review", "draft"} or item.get("reviews") for item in current.values()):
            raise ValueError("当前课程已进入审核，不能被 AI 草稿覆盖")
        revision = chapter["sourceRevisions"][-1]
        from infrastructure.runtime.job_snapshot import current_job_runtime_snapshot
        generation_key = f"chapter:{chapter_id}:revision:{revision['sourceRevisionId']}:record:{expected_record_version}:ai-v1"
        payload = {
            "chapterId": chapter_id,
            "sourceRevisionId": revision["sourceRevisionId"],
            "expectedRecordVersion": expected_record_version,
            "runtimeSnapshot": runtime_snapshot or current_job_runtime_snapshot(),
            "generationKey": generation_key,
        }
        # Model calls can consume quota; a new attempt requires an explicit teacher retry.
        return self.jobs.create_job("chapter.lesson.generate", payload, idempotency_key=generation_key, max_attempts=1)

    def run_ai_generation(
        self, payload: dict[str, Any], *, cancellation_check: Any = lambda: False,
        execution_context: Any | None = None,
    ) -> dict[str, Any] | CancellableJobResult:
        """Generate outside chapter locks, then compare-and-write the reviewed draft."""
        from application.job_worker import (
            JobCancelled,
            RetryableJobError,
            TerminalJobError,
        )
        from infrastructure.runtime.job_snapshot import use_job_runtime_snapshot
        from infrastructure.runtime.model_runtime import (
            CALLABLE_PROVIDERS,
            ModelSelection,
        )

        chapter_id = str(payload["chapterId"])
        chapter = self.store.load_chapter(chapter_id)
        if not chapter or chapter.get("deletedAt"):
            raise TerminalJobError("章节不存在")
        revision_id = str(payload["sourceRevisionId"])
        expected_version = payload.get("expectedRecordVersion")
        if not isinstance(expected_version, int) or isinstance(expected_version, bool):
            raise TerminalJobError("章节版本快照无效")
        generation_key = str(payload.get("generationKey") or f"chapter:{chapter_id}:revision:{revision_id}:record:{expected_version}:ai-v1")
        completed = (chapter.get("aiGenerationRuns") or {}).get(generation_key)
        if isinstance(completed, dict):
            result_payload = completed.get("result")
            return result_payload if isinstance(result_payload, dict) else {str(key): value for key, value in completed.items()}
        source = self._source_revision(chapter, revision_id)
        if source is None or chapter["sourceRevisions"][-1]["sourceRevisionId"] != revision_id:
            raise TerminalJobError("来源已修订，请基于最新版本重新生成")
        if chapter.get("recordVersion") != expected_version:
            raise TerminalJobError("章节已编辑或审核，请刷新后重新发起生成")
        if cancellation_check():
            raise JobCancelled()
        excerpt = draft_source_excerpt(source)
        schema = quality_draft_schema(chapter["subject"], source=excerpt, teaching_mode=chapter.get("teachingMode", "practice"))
        if chapter.get("teachingMode") == "tutorial":
            instruction = (
                "依据 SOURCE_JSON 为教师生成一个连贯的中文教程章节，不出题、不生成答案或评分标准。"
                "先规划学习目标，再依次讲解概念或方法、用教材中的示例示范，最后总结。"
                "输出 sections，恰好四项，kind 依次为 objectives/explanation/example/summary，"
                "每项含 title/text/citations。每项内容须由来源支持，不得编造事实或例子。"
                "citations 使用已有 sourceRevisionId/page/sentenceId，regionId 和 quote 填 null。"
                "只生成待教师复核的草稿。\n"
            )
        else:
            instruction = (
                "为教师编辑工作台生成中文课程草稿。只能依据 SOURCE_JSON，不得补造教材事实、数学条件或答案。引用必须使用 SOURCE_JSON 中现有的 sentenceId，不得自行编造或重新编号。每条 citations 必须含 sourceRevisionId/page/sentenceId/regionId/quote 五字段；无值填 null，sentenceId 或 regionId 至少有一个非空，quote 固定填 null，服务端会按有效句子 ID 填入原文；不要重新抄写或改写 OCR 引文。每段内容都必须提供 citations。所有输出只是待教师复核的草稿。\n"
                "数学须提供 concept/conditions/example(prompt,answer,steps,citations)、恰好三级 hints(每项 text,citations)、check(prompt,answer,citations)。条件缺失或无法据来源作答时拒绝生成。\n"
                "英语须提供四题 questions，kind 分别为 word_meaning/reference/explicit/inference，每项含 prompt、answer、citations、teacherVariants（建议答案变体）和 rubric（评分要点）；变体与rubric明确是待教师审核建议。推断题也须引用原文依据。\n"
            )
        prompt = (
            f"{instruction}"
            f"CHAPTER_JSON={json.dumps({'subject': chapter['subject'], 'title': chapter['title']}, ensure_ascii=False)}\n"
            f"SOURCE_JSON={json.dumps(excerpt, ensure_ascii=False)}"
        )
        schema_fingerprint = hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prompt_fingerprint = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        runtime_run: dict[str, Any] = {}
        stage = "model_generation"
        try:
            selection_config = (payload.get("runtimeSnapshot") or {}).get("generation") or {}
            provider = selection_config.get("provider")
            if provider not in CALLABLE_PROVIDERS | {"mock"} or not selection_config.get("model"):
                raise ValueError("后台任务 Runtime 选择快照无效")
            with use_job_runtime_snapshot(payload):
                draft, runtime_run = self.generation_runtime.generate_json(
                    prompt, schema, max_tokens=2400, task="chapter_lesson_draft",
                    selection=ModelSelection(provider, str(selection_config["model"])),
                )
            stage = "draft_validation"
            documents, issues = build_quality_draft(chapter, source, draft)
            excerpt_pages = [page["page"] for page in excerpt["pages"]]
            if sum(len(page.get("sentences", [])) for page in excerpt["pages"]) < sum(len(page.get("sentences", [])) for page in source["pages"]):
                for document in documents:
                    document["blocks"].insert(0, {"id": f"{document['lessonId']}-scope", "type": "markdown", "title": "本次教学范围",
                        "payload": {"markdown": f"本草稿使用第 {excerpt_pages[0]}–{excerpt_pages[-1]} 页的起始段落节选，尚未覆盖整章。完整章节原文已保留，请教师复核后发布。"}})
        except JobCancelled:
            raise
        except Exception as error:
            safe_runtime = getattr(error, "runtime_run", None)
            if isinstance(safe_runtime, dict):
                runtime_run = safe_runtime
            message = f"章节草稿来源校验失败：{error}" if isinstance(error, ChapterDraftValidationError) else "章节草稿生成或来源校验失败"
            raise RetryableJobError(message, details={
                "stage": stage, "errorType": type(error).__name__,
                "sourceFingerprint": source.get("fingerprint"), "promptSha256": prompt_fingerprint,
                "schemaSha256": schema_fingerprint, "runtime": _safe_runtime_audit(runtime_run),
            }) from error
        if cancellation_check():
            raise JobCancelled()
        prior_ids: list[str] = []
        prior_status = str(chapter.get("status") or "in_review")
        prior_review_issues = copy.deepcopy(chapter.get("reviewIssues") or [])
        persisted_version = int(expected_version)
        with self.store.chapter_lock(chapter_id):
            with self.store.atomic() as connection:
                current_chapter = self.store.load_chapter(chapter_id)
                if not current_chapter or current_chapter.get("recordVersion") != expected_version or current_chapter["sourceRevisions"][-1]["sourceRevisionId"] != revision_id:
                    raise TerminalJobError("生成期间章节或来源已变化，草稿未写入")
                current_source = self._source_revision(current_chapter, revision_id)
                if current_source and current_source.get("uploadId"):
                    from persistence.legacy_cleanup_guards import (
                        lock_upload_for_legacy_write,
                        tombstoned_ids,
                    )

                    _upload, marker = lock_upload_for_legacy_write(connection, str(current_source["uploadId"]))
                    if (
                        chapter_id in tombstoned_ids(marker, "chapterIds")
                        or (execution_context is not None
                            and execution_context.job_id in tombstoned_ids(marker, "jobIds"))
                    ):
                        raise TerminalJobError("该历史章节已撤回，旧生成任务不能重新写入")
                if execution_context is not None:
                    from sqlalchemy import select

                    from persistence.schema import background_jobs

                    current_job = connection.execute(select(background_jobs.c.job_id).where(
                        background_jobs.c.job_id == execution_context.job_id,
                        background_jobs.c.status == "running",
                        background_jobs.c.lease_owner == execution_context.worker_id,
                        background_jobs.c.attempt_count == execution_context.attempt_count,
                        background_jobs.c.lease_expires_at > time.time(),
                        background_jobs.c.cancel_requested.is_(False),
                    ).with_for_update()).scalar_one_or_none()
                    if current_job is None:
                        raise TerminalJobError("生成任务租约已过期或已被接管，草稿未写入")
                current_items = [item for item in current_chapter.get("lessons", []) if item.get("lessonId") in current_chapter.get("currentLessonIds", [])]
                if any(item.get("status") not in {"in_review", "needs_review", "draft"} or item.get("reviews") for item in current_items):
                    raise TerminalJobError("生成期间教师已开始审核，草稿未覆盖现有课程")
                new_ids = [doc["lessonId"] for doc in documents]
                prior_ids = list(current_chapter.get("currentLessonIds", []))
                prior_status = str(current_chapter.get("status") or "in_review")
                prior_review_issues = copy.deepcopy(current_chapter.get("reviewIssues") or [])
                for old in current_items:
                    old["supersededByGeneration"] = True
                for document in documents:
                    self.store.save_lesson(document)
                current_chapter["lessons"].extend({"lessonId": document["lessonId"], "sourceRevisionId": revision_id,
                    "status": "in_review", "sourceLocator": document["sourceLocator"], "reviewIssues": document["reviewIssues"],
                    "generationMethod": "ai_source_constrained", "reviews": []} for document in documents)
                current_chapter["currentLessonIds"] = new_ids
                current_chapter["reviewIssues"] = list(current_chapter.get("reviewIssues", [])) + issues
                current_chapter["status"] = "in_review"
                result = {"chapterId": chapter_id, "sourceRevisionId": revision_id, "lessonIds": new_ids,
                          "status": "in_review", "humanReviewRequired": True}
                current_chapter.setdefault("aiGenerationRuns", {})[generation_key] = {
                    "result": result,
                    "audit": {"sourceRevisionId": revision_id, "sourceFingerprint": source.get("fingerprint"),
                              "promptSha256": prompt_fingerprint, "schemaSha256": schema_fingerprint,
                              "runtime": _safe_runtime_audit(runtime_run), "createdAt": time.time()},
                }
                self.store.save_chapter(current_chapter)
                persisted_version = int(current_chapter["recordVersion"])

        def rollback_cancelled_generation() -> None:
            """Compensate only while no teacher has touched this exact generation."""
            with self.store.chapter_lock(chapter_id):
                with self.store.atomic():
                    latest = self.store.load_chapter(chapter_id)
                    if (not latest or latest.get("recordVersion") != persisted_version
                            or latest.get("currentLessonIds") != new_ids):
                        return
                    latest["lessons"] = [item for item in latest.get("lessons", []) if item.get("lessonId") not in new_ids]
                    for item in latest.get("lessons", []):
                        if item.get("lessonId") in prior_ids:
                            item.pop("supersededByGeneration", None)
                    latest["currentLessonIds"] = prior_ids
                    latest["status"] = prior_status
                    latest["reviewIssues"] = prior_review_issues
                    latest.get("aiGenerationRuns", {}).pop(generation_key, None)
                    self.store.save_chapter(latest)
                    for document in documents:
                        saved = self.store.load_lesson(document["lessonId"])
                        if saved:
                            saved["status"] = "archived"
                            self.store.save_lesson(saved)

        return CancellableJobResult(result, on_cancel=rollback_cancelled_generation)
