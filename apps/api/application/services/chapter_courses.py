"""Deterministic, source-grounded chapter source revisions and course workflow.

This module owns immutable source revisions (reused by ``CoursewareService``),
template generation, teacher review, lesson editing, and chapter publication.
AI draft generation and published attempt evaluation live in
``chapter_ai_generation.py`` and ``chapter_learning.py``.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any
from urllib.parse import urlparse

from application.services.chapter_ai_generation import ChapterAiGenerationMixin
from application.services.chapter_base import (
    _refs_resolve,
    _serialize_chapter_mutation,
    _strip_answers,
    _validate_tutorial,
)
from application.services.chapter_learning import ChapterLearningMixin
from application.services.chapter_source_preview import file_hash, source_file
from domain.chapters.english import evaluate_english_chapter_attempt
from domain.chapters.source import fingerprint, pages_from_upload, sentences
from domain.chapters.templates import build_chapter_lessons
from ocr_quality import formula_problems


class ChapterCourseService(ChapterAiGenerationMixin, ChapterLearningMixin):
    """Manage source revisions, human review, immutable publications, and attempts."""

    def _normalize_source(self, raw: dict[str, Any], *, allow_blank_source_pages: bool = False) -> dict[str, Any]:
        source = dict(raw)
        pages = list(source.get("pages") or [])
        job = None
        if source.get("uploadId"):
            job = self.store.load_job(str(source["uploadId"]))
            if not job:
                raise LookupError("上传任务不存在")
            if job.get("status") not in {"complete", "completed", "ready"}:
                raise ValueError("上传或 OCR 任务尚未完成")
            persisted_pages = pages_from_upload(job)
            if pages:
                persisted_by_page = {int(item["page"]): str(item["text"]).strip() for item in persisted_pages}
                for page in pages:
                    stored_text = persisted_by_page.get(int(page["page"]))
                    if stored_text is None and allow_blank_source_pages and not str(page.get("text") or "").strip():
                        continue
                    if stored_text is None or " ".join(str(page.get("text") or "").split()) != " ".join(stored_text.split()):
                        raise ValueError(f"第 {page['page']} 页文本与上传任务中的 OCR 快照不一致")
            else:
                pages = persisted_pages
        if not pages:
            raise ValueError("来源缺少已完成 OCR 的逐页文本")
        flag_map = {int(item["page"]): list(item.get("flags") or []) for item in source.get("pageFlags") or []}
        if any(page_number < (source.get("pageStart") or 1) or page_number > (source.get("pageEnd") or 100_000)
               for page_number in flag_map):
            raise ValueError("页标记必须位于本次导入页段内")
        from ocr_quality import evaluate_page_quality
        for page in pages:
            page["flags"] = list(dict.fromkeys([*(page.get("flags") or []), *flag_map.get(int(page["page"]), [])]))
            blank_candidate = allow_blank_source_pages and not str(page.get("text") or "").strip()
            if blank_candidate:
                page["flags"] = [flag for flag in page["flags"] if flag != "unreadable"]
            quality = evaluate_page_quality(str(page.get("text") or ""), page_number=int(page["page"]), provider="none", retry_count=2)
            if quality.get("formulaReview") and not blank_candidate and "unreadable" not in page["flags"]:
                page["flags"].append("unreadable")
        pages.sort(key=lambda item: int(item["page"]))
        page_numbers = [int(item["page"]) for item in pages]
        if len(page_numbers) != len(set(page_numbers)):
            raise ValueError("来源页码重复")
        start = source.get("pageStart") or page_numbers[0]
        end = source.get("pageEnd") or page_numbers[-1]
        if end < start or end - start + 1 > 80:
            raise ValueError("章节页段必须在 1 到 80 页之间")
        pages = [page for page in pages if start <= int(page["page"]) <= end]
        page_numbers = [int(page["page"]) for page in pages]
        if start > end or not page_numbers:
            raise ValueError("来源页码范围无效")
        missing = sorted(set(range(start, end + 1)) - set(page_numbers))
        normalized_pages = []
        for page in pages:
            text = str(page.get("text") or "").strip()
            regions = [dict(region) for region in page.get("regions") or []]
            if any(region["x"] + region["width"] > 1 or region["y"] + region["height"] > 1 for region in regions):
                raise ValueError("来源区域必须位于归一化页面边界内")
            region_ids = [region.get("regionId") for region in regions if region.get("regionId")]
            if len(region_ids) != len(set(region_ids)):
                raise ValueError("同一页来源区域 ID 不能重复")
            normalized_pages.append({
                "page": int(page["page"]), "text": text,
                "regions": regions, "flags": list(page.get("flags") or []), "sentences": [],
            })
        original = source_file(self.store, job) if job is not None else None
        original_hash = file_hash(original) if original is not None else None
        source_url = str(raw.get("sourceUrl") or "").strip() or None
        if source_url:
            parsed_url = urlparse(source_url)
            if parsed_url.scheme != "https" or not parsed_url.netloc:
                raise ValueError("教材来源 URL 必须使用 HTTPS")
        source_title = str(raw.get("sourceTitle") or "").strip() or None
        attribution_text = str(raw.get("attributionText") or "").strip() or None
        distribution_scope = str(raw.get("distributionScope") or "private")
        if distribution_scope not in {"private", "classroom", "public"}:
            raise ValueError("教材分发范围无效")
        source_version = str(source.get("sourceVersion") or "1")
        return {
            "sourceFileSha256": original_hash,
            "uploadId": source.get("uploadId"), "sourceVersion": source_version,
            "license": source.get("license"), "sourceTitle": source_title,
            "sourceUrl": source_url, "attributionText": attribution_text,
            "distributionScope": distribution_scope,
            "pageStart": start, "pageEnd": end, "pages": normalized_pages,
            "fingerprint": fingerprint({
                "sourceVersion": source_version, "license": source.get("license"),
                "sourceTitle": source_title, "sourceUrl": source_url,
                "attributionText": attribution_text, "distributionScope": distribution_scope,
                "pages": normalized_pages, "sourceFileSha256": original_hash,
            }),
            "missingPages": missing,
        }

    def create(
        self,
        request: dict[str, Any],
        *,
        execution_context: Any | None = None,
        source_guard: dict[str, Any] | None = None,
        allow_blank_source_pages: bool = False,
    ) -> dict[str, Any]:
        source = self._normalize_source(request["source"], allow_blank_source_pages=allow_blank_source_pages)
        chapter_id = uuid.uuid4().hex
        revision_id = uuid.uuid4().hex
        for page in source["pages"]:
            page["sentences"] = sentences(page["text"], page["page"], revision_id)
        issues = self._source_issues(source, allow_blank_source_pages=allow_blank_source_pages)
        now = time.time()
        chapter = {
            "chapterId": chapter_id, "subject": request["subject"], "title": request["title"],
            "teachingMode": request.get("teachingMode", "practice"),
            "status": "needs_review" if issues else "draft", "version": 1, "recordVersion": 1,
            "sourceRevisions": [{"sourceRevisionId": revision_id, **source, "issues": issues, "createdAt": now}],
            "lessons": [], "currentLessonIds": [], "reviewIssues": issues,
            "publicationId": None, "publications": [], "createdAt": now,
        }
        if request.get("sourcePreparationJobId"):
            chapter["sourcePreparationJobId"] = str(request["sourcePreparationJobId"])
        self.store.create_chapter(
            chapter, execution_context=execution_context, source_guard=source_guard,
        )
        return chapter

    @_serialize_chapter_mutation
    def delete(self, chapter_id: str) -> dict[str, str]:
        """Hide a course while retaining sources, publications and learner history."""
        chapter = self._require_chapter(chapter_id, detail="课程不存在或已删除")
        lookup = getattr(self.jobs, "latest_for_payload", None)
        current = lookup("chapter.lesson.generate", "chapterId", chapter_id) if callable(lookup) else None
        if isinstance(current, dict) and current["status"] in {"queued", "running"}:
            self.jobs.request_cancel(current["jobId"])
        chapter["deletedAt"] = time.time()
        self.store.save_chapter(chapter)
        return {"status": "deleted", "chapterId": chapter_id}

    @_serialize_chapter_mutation
    def revise(self, chapter_id: str, request: dict[str, Any]) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        self._require_version(chapter, request.get("expectedRecordVersion"))
        source = self._normalize_source(request["source"])
        if source["fingerprint"] == chapter["sourceRevisions"][-1]["fingerprint"]:
            raise ValueError("来源内容未发生变化")
        issues = self._source_issues(source)
        revision = {"sourceRevisionId": uuid.uuid4().hex, **source, "issues": issues, "createdAt": time.time()}
        for page in revision["pages"]:
            page["sentences"] = sentences(page["text"], page["page"], revision["sourceRevisionId"])
        chapter["sourceRevisions"].append(revision)
        chapter["version"] += 1
        chapter["currentLessonIds"] = []
        chapter["reviewIssues"] = issues
        chapter["status"] = "needs_review" if issues else "draft"
        for item in chapter.get("lessons", []):
            if item.get("status") in {"draft", "in_review", "needs_review", "approved"}:
                item["status"] = "needs_review"
                item.setdefault("reviewIssues", []).append({"code": "source_revision_changed", "message": "来源已修订，需要重新核对"})
                lesson = self.store.load_lesson(item["lessonId"])
                if lesson:
                    lesson["status"] = "needs_review"
                    self.store.save_lesson(lesson)
        self.store.save_chapter(chapter)
        return self.get(chapter_id)

    @staticmethod
    def _source_issues(
        source: dict[str, Any], *, allow_blank_source_pages: bool = False,
    ) -> list[dict[str, str]]:
        flag_codes = {
            "missing_conditions": "missing_condition", "wrong_figure": "wrong_figure",
            "missing_page": "missing_page", "unreadable": "unreadable_source",
            "formula_mismatch": "formula_mismatch",
        }
        issues = [{"code": "missing_page", "message": f"页段缺页：{page}"} for page in source["missingPages"]]
        if source.get("distributionScope", "private") != "private" and not source.get("license"):
            issues.append({"code": "source_license_missing", "message": "请记录来源许可或材料授权依据"})
        for page in source["pages"]:
            if not page["text"] and not allow_blank_source_pages:
                issues.append({"code": "missing_source_text", "message": f"第 {page['page']} 页没有可核对文本"})
            for problem in formula_problems(page["text"]):
                issues.append({"code": problem, "message": f"第 {page['page']} 页公式结构损坏，请对照原页修订来源：{problem}"})
            for flag in page["flags"]:
                if mapped := flag_codes.get(flag):
                    issues.append({"code": mapped, "message": f"第 {page['page']} 页需要复核：{flag}"})
            if re.search(r"(?:若|如果|当|且|并且|其中|满足条件)\s*$", page["text"]):
                issues.append({"code": "incomplete_condition", "message": f"第 {page['page']} 页结尾可能缺少条件或结论"})
        return issues

    @_serialize_chapter_mutation
    def generate(self, chapter_id: str) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        if chapter.get("currentLessonIds"):
            return self.get(chapter_id)
        if chapter.get("teachingMode") == "tutorial":
            raise ValueError("教程请使用 AI 讲解生成，模板出题不适用于教程")
        source = chapter["sourceRevisions"][-1]
        documents, issues = build_chapter_lessons(chapter, source)
        revision_id = source["sourceRevisionId"]
        for document in documents:
            self.store.save_lesson(document)
        chapter["currentLessonIds"] = [document["lessonId"] for document in documents]
        chapter["reviewIssues"] = issues
        chapter["status"] = "in_review"
        chapter["lessons"].extend(
            {"lessonId": document["lessonId"], "sourceRevisionId": revision_id, "status": "in_review",
             "sourceLocator": document["sourceLocator"], "reviewIssues": []}
            for document in documents
        )
        self.store.save_chapter(chapter)
        return self.get(chapter_id)

    @_serialize_chapter_mutation
    def review(
        self, chapter_id: str, lesson_id: str, decision: str, reviewer: str,
        note: str = "", expected_record_version: int | None = None,
    ) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        self._require_version(chapter, expected_record_version)
        if lesson_id not in chapter.get("currentLessonIds", []):
            raise LookupError("当前来源修订中找不到该课程")
        lesson = self.store.load_lesson(lesson_id)
        if not lesson:
            raise LookupError("课程不存在")
        payload = lesson.get("questionPayload") or {}
        question = payload.get("question") or {}
        quality = payload.get("quality") or {}
        ai_review_pending = str(quality.get("reviewBasis") or "").startswith("ai_")
        if decision == "approve" and chapter.get("teachingMode") == "tutorial":
            _validate_tutorial(lesson, chapter["sourceRevisions"][-1])
            payload["quality"] = {"status": "ready", "errors": [], "reviewBasis": "teacher_approved_tutorial", "reviewer": reviewer}
            lesson["questionPayload"] = payload
        if decision == "approve" and ai_review_pending and chapter.get("teachingMode") != "tutorial":
            accepted = question.get("acceptedAnswers") or question.get("correctAnswers") or []
            expected_answer = (question.get("answerSpec") or {}).get("expected")
            if not accepted and expected_answer is not None and str(expected_answer).strip():
                accepted = [str(expected_answer)]
            if not question.get("prompt") or not accepted:
                raise ValueError("请先核对并填写题目与候选答案")
            revision_id = question.get("sourceRevisionId")
            if not _refs_resolve(question.get("requiredEvidenceRefs") or [], str(revision_id or ""), self._revision_pages(chapter, revision_id)):
                raise ValueError("请先核对答案引用是否属于对应来源页")
            if chapter["subject"] == "english":
                unique_accepted = list(dict.fromkeys(accepted))
                question["acceptedAnswers"] = unique_accepted
                question["correctAnswers"] = list(unique_accepted)
                if question.get("variantReviewStatus") != "teacher_confirmed":
                    question["teacherVariants"] = []
                question["variantReviewStatus"] = "teacher_approved"
                question["rubric"] = {**dict(question.get("rubric") or {}), "supportStatus": "supported"}
            payload["quality"] = {"status": "ready", "errors": [], "reviewBasis": "teacher_approved_ai_draft", "reviewer": reviewer}
            lesson["questionPayload"] = payload
        lesson.setdefault("reviews", []).append({"reviewer": reviewer, "decision": decision, "note": note, "createdAt": time.time()})
        lesson["status"] = "approved" if decision == "approve" else "needs_review"
        self.store.save_lesson(lesson)
        for item in chapter["lessons"]:
            if item["lessonId"] == lesson_id:
                item["status"] = lesson["status"]
                item["reviews"] = lesson["reviews"]
        chapter["status"] = "in_review"
        self.store.save_chapter(chapter)
        return self.get(chapter_id)

    @_serialize_chapter_mutation
    def edit_lesson(self, chapter_id: str, lesson_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Save a teacher-authored question and answer tied to a current source page."""
        chapter = self.store.load_chapter(chapter_id)
        if not chapter or lesson_id not in chapter.get("currentLessonIds", []):
            raise LookupError("当前修订中找不到该课程")
        self._require_version(chapter, request.get("expectedRecordVersion"))
        if chapter.get("teachingMode") == "tutorial":
            raise ValueError("教程没有检查题，请重新生成讲解草稿")
        revision = chapter["sourceRevisions"][-1]
        page_data = next((page for page in revision["pages"] if page["page"] == request["page"]), None)
        if request["sourceRevisionId"] != revision["sourceRevisionId"] or page_data is None:
            raise ValueError("题目依据必须来自当前来源修订和已导入页码")
        lesson = self.store.load_lesson(lesson_id)
        if not lesson:
            raise LookupError("课程不存在")
        payload = lesson.get("questionPayload") or {}
        question = payload.get("question") or {}
        question["prompt"] = request["prompt"]
        question["sourceRevisionId"] = revision["sourceRevisionId"]
        locator = {"sourceRevisionId": revision["sourceRevisionId"], "page": request["page"], "regions": page_data["regions"]}
        default_sentence = page_data.get("sentences", [None])[0]
        default_refs = [{
            "sourceRevisionId": revision["sourceRevisionId"], "page": request["page"],
            **({"sentenceId": default_sentence["sentenceId"], "quote": default_sentence["text"]}
               if default_sentence else {"quote": page_data["text"]}),
        }]
        required_refs = request.get("requiredEvidenceRefs") or default_refs
        if not _refs_resolve(required_refs, revision["sourceRevisionId"], revision["pages"]):
            raise ValueError("答案依据必须指向当前来源中的句子或区域")
        question["sourceLocator"] = locator
        question["subject"] = chapter["subject"]
        question["requiredEvidenceRefs"] = required_refs
        if chapter["subject"] == "english":
            accepted = request.get("acceptedAnswers") or [request["answer"]]
            teacher_variants = request.get("teacherVariants")
            if teacher_variants is not None:
                if not isinstance(teacher_variants, list) or any(not isinstance(item, str) or not item.strip() for item in teacher_variants):
                    raise ValueError("教师确认的英语答案变体格式无效")
                cleaned_variants = [item.strip() for item in teacher_variants]
                accepted = list(dict.fromkeys([request["answer"], *cleaned_variants]))
                question["teacherVariants"] = cleaned_variants
                question["variantReviewStatus"] = "teacher_confirmed"
            question.update({
                "questionKind": request["questionKind"], "answerMode": request["answerMode"],
                "acceptedAnswers": accepted, "correctAnswers": [request["answer"]],
                "rubric": request.get("rubric") or {"supportStatus": "needs_review" if request["questionKind"] == "inference" else "supported"},
            })
        if chapter["subject"] == "math" and request["answerType"] == "numeric":
            question["questionType"] = "numeric"
            question["answerSpec"] = {"expected": request["answer"], "answerType": "numeric"}
            question.pop("correctAnswers", None)
            question.pop("evaluation", None)
        else:
            question["questionType"] = "short-answer"
            question["evaluation"] = {"mode": "deterministic"}
            question["correctAnswers"] = (question["acceptedAnswers"] if chapter["subject"] == "english"
                                          else [request["answer"]])
            question.pop("answerSpec", None)
        old_quality = payload.get("quality") or {}
        if str(old_quality.get("reviewBasis") or "").startswith("ai_"):
            payload["quality"] = {"status": "needs_review", "errors": ["教师已编辑，请确认检查题、提示和来源依据"], "reviewBasis": "ai_edited_pending_approval"}
        else:
            payload["quality"] = {"status": "ready", "errors": [], "reviewBasis": "teacher_authored"}
        lesson["questionPayload"] = payload
        lesson["sourceRevisionId"] = revision["sourceRevisionId"]
        lesson["sourceLocator"] = question["sourceLocator"]
        for block in lesson.get("blocks", []):
            # English reading blocks are immutable excerpts, not authored explanations.
            if chapter["subject"] == "math" and block.get("type") == "markdown" and request.get("conceptMarkdown") is not None:
                block["payload"]["markdown"] = request["conceptMarkdown"]
                block["payload"]["text"] = request["conceptMarkdown"]
            if block.get("type") == "annotation" and request.get("exampleText") is not None:
                block["payload"]["text"] = request["exampleText"]
            if block.get("type") == "hint":
                level = int(block.get("payload", {}).get("level", 1))
                reviewed_hints = request.get("hints")
                if isinstance(reviewed_hints, list) and level <= len(reviewed_hints):
                    block["payload"]["hint"] = reviewed_hints[level - 1]
                elif request.get("hint") is not None and level == 1:
                    block["payload"]["hint"] = request["hint"]
            block.setdefault("payload", {})["sourceLocator"] = question["sourceLocator"]
            if block.get("type") == "quiz":
                block["payload"]["questionId"] = lesson_id
                block["payload"]["prompt"] = request["prompt"]
        lesson["status"] = "in_review"
        lesson.pop("reviews", None)
        lesson["reviewIssues"] = []
        self.store.save_lesson(lesson)
        chapter["reviewIssues"] = [issue for issue in chapter.get("reviewIssues", []) if issue.get("lessonId") != lesson_id]
        for item in chapter["lessons"]:
            if item["lessonId"] == lesson_id:
                item["status"] = "in_review"
                item.pop("reviews", None)
                item["reviewIssues"] = []
        self.store.save_chapter(chapter)
        return self.get(chapter_id)

    @_serialize_chapter_mutation
    def publish(self, chapter_id: str) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        source = chapter["sourceRevisions"][-1]
        if chapter.get("publicationId") and chapter.get("status") == "published" and chapter["currentLessonIds"]:
            return {"chapterId": chapter_id, "publicationId": chapter["publicationId"], "version": chapter["version"], "status": "published"}
        if source.get("issues") or self._source_issues(source) or not chapter.get("currentLessonIds"):
            raise ValueError("来源缺页、缺文本或含待处理视觉/条件问题，不能发布")
        if chapter.get("reviewIssues"):
            raise ValueError("课程存在待处理复核项，不能发布")
        lessons = [self.store.load_lesson(lesson_id) for lesson_id in chapter["currentLessonIds"]]
        if any(not lesson or lesson.get("status") != "approved" for lesson in lessons):
            raise ValueError("所有课程都必须由教师明确批准后才能发布")
        if any((lesson.get("questionPayload") or {}).get("quality", {}).get("status") != "ready" for lesson in lessons):
            raise ValueError("存在缺少客观答案的检查题，请教师补充后再发布")
        for lesson in lessons:
            if chapter.get("teachingMode") == "tutorial":
                _validate_tutorial(lesson, source)
                continue
            question = (lesson.get("questionPayload") or {}).get("question") or {}
            revision_id = question.get("sourceRevisionId")
            if not isinstance(revision_id, str) or not _refs_resolve(
                question.get("requiredEvidenceRefs") or [], revision_id, self._revision_pages(chapter, revision_id),
            ):
                raise ValueError(f"课程 {lesson['lessonId']} 的答案依据无法定位到当前来源")
        if chapter["subject"] == "english" and chapter.get("teachingMode") != "tutorial":
            for lesson in lessons:
                question = (lesson.get("questionPayload") or {}).get("question") or {}
                accepted = question.get("acceptedAnswers") or []
                check = evaluate_english_chapter_attempt(
                    question=question, answer={"value": accepted[0]} if accepted else {},
                    evidence_refs=question.get("requiredEvidenceRefs") or [],
                    source_pages=self._revision_pages(chapter, question.get("sourceRevisionId")),
                )
                if check["assessment"] != "correct":
                    raise ValueError(f"课程 {lesson['lessonId']} 的答案依据尚未审核通过")
        now = time.time()
        publication = self.store.create_chapter_publication(
            publication_id=uuid.uuid4().hex, title=chapter["title"],
            source_upload_id=source.get("uploadId"), lesson_ids=chapter["currentLessonIds"],
            status="draft", created_at=now, version=chapter["version"],
            revision_of=chapter.get("publicationId"),
        )
        self.store.update_publication_status(publication["publicationId"], "in_review")
        publication = self.store.update_publication_status(publication["publicationId"], "published")
        chapter["publicationId"] = publication["publicationId"]
        chapter["status"] = "published"
        for item in chapter["lessons"]:
            if item["lessonId"] in chapter["currentLessonIds"]:
                item["status"] = "published"
        chapter["publications"].append({
            "publicationId": publication["publicationId"], "version": chapter["version"],
            "sourceRevisionId": source["sourceRevisionId"], "publishedAt": now,
        })
        self.store.save_chapter(chapter)
        return {"chapterId": chapter_id, "publicationId": publication["publicationId"], "version": publication["version"], "status": "published"}


__all__ = ["ChapterCourseService", "_strip_answers"]
