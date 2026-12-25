"""Published chapter student projection, discipline attempts, and English review."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from answer_evaluator import evaluate_structured_answer
from application.services.chapter_base import (
    ChapterCourseBase,
    _ref_matches_page,
    _strip_answers,
)
from domain.chapters.english import evaluate_english_chapter_attempt
from domain.questions.student_view import student_question_payload


class ChapterLearningMixin(ChapterCourseBase):
    """Serve published chapter snapshots and record math/English student attempts."""

    @staticmethod
    def _resolved_english_attempt(result: dict[str, Any]) -> dict[str, Any]:
        reviews = result.get("reviews") or []
        if reviews:
            latest = reviews[-1]
            result["assessment"] = latest["decision"]
            result["feedback"] = {**(result.get("feedback") or {}), "reviewer": latest["reviewer"], "reviewNote": latest["note"]}
        return result

    @classmethod
    def _resolve_attempt(cls, result: dict[str, Any]) -> dict[str, Any]:
        return cls._resolved_english_attempt(result) if result.get("subject") == "english" else result

    def get_published(self, chapter_id: str, publication_id: str | None = None) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id, detail="已发布章节不存在")
        if not chapter.get("publicationId"):
            raise LookupError("已发布章节不存在")
        publication_id = publication_id or chapter["publicationId"]
        if not self._has_publication(chapter, publication_id):
            raise LookupError("该发布版本不属于此章节")
        publication = self.store.load_publication(publication_id)
        if not publication or publication.get("status") != "published":
            raise LookupError("已发布章节不存在")
        lessons = []
        for lesson in publication["lessons"]:
            question = (lesson.get("questionPayload") or {}).get("question") or {}
            if chapter.get("teachingMode") == "tutorial":
                refs = [ref for block in lesson["blocks"] for ref in block.get("payload", {}).get("sourceRefs", [])]
                first = refs[0]
                question = {
                    "sourceRevisionId": first["sourceRevisionId"],
                    "sourceLocator": {"sourceRevisionId": first["sourceRevisionId"], "page": first["page"], "regions": []},
                    "requiredEvidenceRefs": refs,
                }
            locator = question.get("sourceLocator") or {}
            referenced_pages = {reference.get("page") for reference in question.get("requiredEvidenceRefs", []) if isinstance(reference, dict)}
            referenced_pages.add(locator.get("page"))
            lessons.append({
                "lessonId": lesson["lessonId"], "title": lesson["title"], "version": lesson["version"],
                "status": lesson["status"], "knowledgePoints": lesson["knowledgePoints"],
                "blocks": _strip_answers(lesson["blocks"]),
                "questionPayload": ({"question": None} if chapter.get("teachingMode") == "tutorial" else student_question_payload(lesson.get("questionPayload"))),
                "sourceRevisionId": question.get("sourceRevisionId"),
                "sourceLocator": question.get("sourceLocator"),
                "evidenceOptions": self._evidence_options_for_pages(chapter, question.get("sourceRevisionId"), referenced_pages),
            })
        return {
            "chapterId": chapter_id, "subject": chapter["subject"], "title": chapter["title"],
            "teachingMode": chapter.get("teachingMode", "practice"),
            "publicationId": publication["publicationId"], "version": publication["version"],
            "status": "published", "lessons": lessons,
        }

    def attempt(self, chapter_id: str, request: dict[str, Any]) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        if chapter.get("teachingMode") == "tutorial":
            raise ValueError("教程没有检查题，无需提交作答")
        publication_id = request.get("publicationId") or chapter.get("publicationId")
        if not self._has_publication(chapter, publication_id):
            raise LookupError("该发布版本不属于此章节")
        publication = self.store.load_publication(publication_id)
        if not publication or publication.get("status") != "published":
            raise LookupError("已发布章节版本不存在")
        lesson = next((item for item in publication["lessons"] if item["lessonId"] == request["lessonId"]), None)
        question = (lesson.get("questionPayload") or {}).get("question") if lesson else None
        if not lesson or not question or request["questionId"] != lesson["lessonId"] or question.get("id") != request["questionId"]:
            raise LookupError("题目不属于该发布版本")
        revision_id = question.get("sourceRevisionId")
        source_pages = self._revision_pages(chapter, revision_id)
        existing = self.store.get_chapter_attempt(request["attemptId"])
        if existing:
            expected = {
                "subject": chapter["subject"], "publicationId": publication_id,
                "learnerId": request["learnerId"], "lessonId": request["lessonId"],
                "answer": request["answer"], "evidenceRefs": request.get("evidenceRefs", []),
            }
            if any(existing.get(key) != value for key, value in expected.items()):
                raise ValueError("attemptId 已用于其他作答")
            return self._resolve_attempt(existing)

        base = {
            "attemptId": request["attemptId"], "subject": chapter["subject"],
            "publicationId": publication_id, "learnerId": request["learnerId"],
            "lessonId": request["lessonId"], "answer": request["answer"],
            "evidenceRefs": request.get("evidenceRefs", []),
        }
        if chapter["subject"] == "english":
            evaluated = evaluate_english_chapter_attempt(
                question=question, answer=request["answer"],
                evidence_refs=request.get("evidenceRefs", []), source_pages=source_pages,
            )
            evaluated["feedback"]["evidence"] = evaluated.pop("evaluationEvidence", {})
            return self._resolved_english_attempt(self.store.save_chapter_attempt({**base, **evaluated}))

        expected_refs = question.get("requiredEvidenceRefs") or []
        evidence_refs = request.get("evidenceRefs", [])
        evidence_verdict = "missing" if not evidence_refs else "supported"
        if not expected_refs:
            evidence_verdict = "needs_review"
        else:
            def ref_key(ref: dict[str, Any]) -> tuple[Any, ...]:
                return tuple(ref.get(key) for key in ("sourceRevisionId", "page", "regionId", "sentenceId"))
            required_keys = {ref_key(ref) for ref in expected_refs}
            received_keys = {ref_key(ref) for ref in evidence_refs}
            if not required_keys.issubset(received_keys):
                evidence_verdict = "mismatch" if received_keys else "missing"
        by_page = {page["page"]: page for page in source_pages}
        if any(not _ref_matches_page(ref, revision_id, by_page, require_locator=False) for ref in evidence_refs):
            evidence_verdict = "mismatch"
        if evidence_verdict != "supported":
            assessment = "incorrect" if evidence_verdict == "mismatch" else "needs_review"
            return self.store.save_chapter_attempt({**base, "assessment": assessment, "evidenceVerdict": evidence_verdict,
                "feedback": {"message": "请提供与题目要求一致的来源依据。"}})

        answer_text = str(request["answer"].get("text") or request["answer"].get("numericAnswer") or request["answer"].get("value") or "")
        evaluated = evaluate_structured_answer(question, answer_text, request["answer"])
        if evaluated is None:
            return self.store.save_chapter_attempt({**base, "assessment": "needs_review", "evidenceVerdict": "supported",
                "feedback": {"message": "当前判题规则无法确定，请交教师复核。"}})
        feedback = {"message": evaluated.get("reply", "已记录作答。"), "evidence": evaluated.get("evaluationEvidence")}
        session_id = "chapter-" + hashlib.sha256(f"{publication_id}\0{request['learnerId']}".encode()).hexdigest()[:48]
        if not self.store.get_learning_session(session_id):
            try:
                self.store.create_chapter_learning_session(session_id=session_id, learner_id=request["learnerId"], publication_id=publication_id, started_at=time.time())
            except Exception:
                if not self.store.get_learning_session(session_id):
                    raise
        submission = {**base, "assessment": evaluated["assessment"], "evidenceVerdict": "supported", "feedback": feedback}
        response = {
            "text": answer_text, "interactionResult": request["answer"], "_evidenceRefs": request.get("evidenceRefs", []),
        }
        result = self.store.record_exercise_attempt(
            attempt_id=request["attemptId"], session_id=session_id, question_id=request["questionId"],
            response=response, assessment=evaluated["assessment"], hint_level=0, duration_ms=0,
            created_at=time.time(), chapter_submission=submission,
        )
        persisted = self.store.get_chapter_attempt(request["attemptId"])
        if not persisted:
            raise RuntimeError("章节作答未能与学习证据一同持久化")
        return {**persisted, "mastery": result.get("mastery")}

    def review_attempt(self, chapter_id: str, attempt_id: str, reviewer: str, decision: str, note: str) -> dict[str, Any]:
        chapter = self.store.load_chapter(chapter_id)
        attempt = self.store.get_chapter_english_attempt(attempt_id)
        if not chapter or not attempt or not self._has_publication(chapter, attempt["publicationId"]):
            raise LookupError("英语作答记录不存在")
        if decision == "correct" and attempt.get("evidenceVerdict") != "supported":
            raise ValueError("来源依据未匹配，不能人工确认答对")
        reviewed = self.store.review_chapter_english_attempt(attempt_id, reviewer, decision, note)
        return self._resolved_english_attempt(reviewed)

    def get_attempt(self, chapter_id: str, attempt_id: str, learner_id: str) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        result = self.store.get_chapter_attempt(attempt_id)
        if not result or result.get("learnerId") != learner_id or not self._has_publication(chapter, result.get("publicationId")):
            raise LookupError("作答记录不存在")
        return self._resolve_attempt(result)

    def get_attempt_for_review(self, chapter_id: str, attempt_id: str) -> dict[str, Any]:
        chapter = self.store.load_chapter(chapter_id)
        result = self.store.get_chapter_attempt(attempt_id)
        if not chapter or not result or not self._has_publication(chapter, result.get("publicationId")):
            raise LookupError("章节作答记录不存在")
        return self._resolve_attempt(result)
