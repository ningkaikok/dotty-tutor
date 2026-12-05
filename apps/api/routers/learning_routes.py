"""可编程课程、互动试卷作答与掌握度的 HTTP 路由。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from auth_context import learner_for_request, require_owner
from domain.contracts.lesson import (
    ExerciseAttemptCreate,
    LearningSessionCreate,
    LearningSyncCreate,
    LessonDocument,
)
from domain.questions.student_view import student_mistake_item
from observability import log_event
from routers._common import http_call


def build_learning_router(*, store: Any, mistake_store: Any | None = None) -> APIRouter:
    router = APIRouter(prefix="/api")

    def require_session(request: Request, session_id: str) -> dict[str, Any]:
        session = store.get_learning_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="学习会话不存在")
        require_owner(request, session["learnerId"])
        return session

    def auto_record_mistake(session_id: str, request: ExerciseAttemptCreate, *, recorded_at: float) -> dict[str, Any] | None:
        if mistake_store is None or request.assessment == "correct":
            return None
        session = store.get_learning_session(session_id)
        publication = store.load_publication(session["publicationId"]) if session else None
        if not session or not publication:
            return None
        lesson = next((
            item for item in publication.get("lessons", [])
            if (item.get("questionPayload") or {}).get("question", {}).get("id") == request.questionId
        ), None)
        if not lesson:
            log_event("learning.mistake.skipped", level=30, session_id=session_id,
                      question_id=request.questionId, reason="published question not found")
            return None
        question = (lesson.get("questionPayload") or {}).get("question") or {}
        has_tutor_only = any(
            isinstance(p, dict) and isinstance(p.get("evaluation"), dict) and p["evaluation"].get("mode") == "tutor"
            for p in (question.get("subQuestions") or [])
        )
        if request.assessment == "partial" and has_tutor_only:
            return None
        mistake = mistake_store.record_published_attempt(
            learner_id=session["learnerId"], publication=publication, lesson=lesson,
            response=request.response, recorded_at=recorded_at,
        )
        log_event("learning.mistake.auto_recorded", session_id=session_id,
                  question_id=request.questionId, mistake_id=mistake["mistakeId"])
        return student_mistake_item(mistake)

    def record_one(session_id: str, attempt: ExerciseAttemptCreate) -> dict[str, Any]:
        received_at = time.time()
        result = http_call(
            store.record_exercise_attempt, value_error_status=422,
            attempt_id=attempt.attemptId or uuid.uuid4().hex, session_id=session_id,
            question_id=attempt.questionId, response=attempt.response, assessment=attempt.assessment,
            hint_level=attempt.hintLevel, duration_ms=attempt.durationMs,
            created_at=min(attempt.createdAt, received_at),
        )
        result["autoMistake"] = auto_record_mistake(session_id, attempt, recorded_at=received_at)
        return result

    @router.post("/lessons")
    def save_lesson(document: LessonDocument) -> dict[str, Any]:
        saved = http_call(store.save_lesson, document.model_dump())
        log_event("lesson.saved", lesson_id=document.lessonId, version=document.version, status=document.status)
        return saved

    @router.get("/lessons/{lesson_id}")
    def get_lesson(lesson_id: str) -> dict[str, Any]:
        lesson = store.load_lesson(lesson_id)
        if not lesson:
            raise HTTPException(status_code=404, detail="课程不存在")
        return lesson

    @router.post("/learning/sessions")
    def create_learning_session(http_request: Request, request: LearningSessionCreate) -> dict[str, Any]:
        learner_id = learner_for_request(http_request, request.learnerId)
        publication = store.load_publication(request.publicationId)
        if not publication or publication["status"] != "published":
            raise HTTPException(status_code=404, detail="已发布互动试卷不存在")
        if store.is_chapter_publication(request.publicationId):
            raise HTTPException(status_code=409, detail="章节作答必须使用带来源依据的章节接口")
        if request.assignmentId:
            assignment = http_call(store.add_assignment_session, assignment_id=request.assignmentId, learner_id=learner_id)
            if assignment["publication_id"] != request.publicationId:
                raise HTTPException(status_code=409, detail="作业与互动试卷不匹配")
        session = http_call(
            store.create_learning_session, session_id=uuid.uuid4().hex, learner_id=learner_id,
            publication_id=request.publicationId, assignment_id=request.assignmentId, started_at=time.time(),
        )
        log_event("learning.session.started", session_id=session["sessionId"], publication_id=request.publicationId)
        return session

    @router.post("/learning/sessions/{session_id}/attempts")
    def record_exercise_attempt(http_request: Request, session_id: str, request: ExerciseAttemptCreate) -> dict[str, Any]:
        require_session(http_request, session_id)
        result = record_one(session_id, request)
        log_event("learning.attempt.recorded", session_id=session_id, question_id=request.questionId,
                  assessment=request.assessment, mastery_score=result["mastery"]["score"])
        return result

    @router.get("/learning/mastery/{learner_id}")
    def list_mastery(http_request: Request, learner_id: str) -> dict[str, Any]:
        learner_id = learner_for_request(http_request, learner_id)
        return {"learnerId": learner_id, "items": store.list_mastery(learner_id)}

    @router.get("/learning/sessions/{session_id}")
    def get_learning_session(request: Request, session_id: str) -> dict[str, Any]:
        return require_session(request, session_id)

    @router.post("/learning/sessions/{session_id}/sync")
    def sync_learning_attempts(http_request: Request, session_id: str, request: LearningSyncCreate) -> dict[str, Any]:
        require_session(http_request, session_id)
        synced = [record_one(session_id, attempt) for attempt in request.attempts]
        log_event("learning.attempts.synced", session_id=session_id, attempt_count=len(synced))
        return {"sessionId": session_id, "synced": synced}

    return router
