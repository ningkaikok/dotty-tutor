"""HTTP boundary for scheduled review practice and progress summaries."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.engine import Engine

from answer_evaluator import evaluate_structured_answer
from application.services.learning_funnel import build_funnel_snapshot
from application.services.review_task_start import (
    ReviewTaskStartConflict,
    start_review_task,
)
from auth_context import learner_for_request, require_owner
from domain.contracts.practice import VariationAnswerRequest
from domain.learning.mastery_policy import decide_next_action, resolve_policy
from domain.questions.student_view import student_review_task
from observability import log_event
from routers._common import http_call
from routers.tutoring_routes import has_meaningful_answer


def review_policy_view(task: dict[str, Any], history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Attach the deterministic policy/gate projection without exposing internals."""
    objective, _, mode = str(task.get("profile") or "unknown:legacy").partition(":")
    try:
        policy = resolve_policy(
            task.get("objectiveType") or objective, task.get("gateMode") or mode,
            task.get("policyVersion") or task.get("scheduleVersion"),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=f"复习任务策略无效：{error}") from error
    completed = [item for item in (history or []) if item.get("status") == "completed"]
    if task.get("status") == "completed" and task not in completed:
        completed.append(task)
    evidence_count = len(completed)
    accuracy = sum(item.get("assessment") == "correct" for item in completed) / evidence_count if evidence_count else 0.0
    raw_evidence = task.get("evaluationEvidence")
    evidence: dict[str, Any] = raw_evidence if isinstance(raw_evidence, dict) else {}
    refs = evidence.get("evidenceRefs") if isinstance(evidence.get("evidenceRefs"), list) else []
    decision = decide_next_action(
        policy, accuracy=accuracy, evidence_count=evidence_count,
        rubric_passed=evidence.get("rubricPassed") if "rubricPassed" in evidence else None,
        confidence=evidence.get("confidence"), evidence_refs=refs,
        assessment=task.get("assessment"), sequence_no=int(task.get("sequenceNo") or 0),
    )
    task["policy"] = {
        "objectiveType": policy.objective_type, "gateMode": policy.gate_mode,
        "policyVersion": policy.policy_version, "profile": policy.profile,
    }
    task["gate"] = decision["gate"]
    task["nextAction"] = decision["nextAction"]
    return task


def build_review_router(
    *, mistake_store: Any, review_store: Any, variation_service: Any, engine: Engine | None = None,
) -> APIRouter:
    router = APIRouter(tags=["review"])

    def require_task(request: Request, task_id: str) -> dict[str, Any]:
        task = review_store.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="复习任务不存在")
        require_owner(request, task["learnerId"])
        return task

    def save_and_view(
        task: dict[str, Any], *, response: dict[str, Any], assessment: str, feedback: str,
        evidence: dict[str, Any], next_action: Any,
    ) -> dict[str, Any]:
        saved = http_call(
            review_store.answer_and_schedule_follow_up, task["taskId"],
            response=response, assessment=assessment, feedback=feedback,
            evaluation_evidence=evidence, next_action=next_action, trigger_evidence_ref=evidence.get("evidenceRef"),
        )
        if not saved:
            raise HTTPException(status_code=409, detail="这项复习任务状态已变化，请刷新")
        return student_review_task(review_policy_view(saved, review_store.list_for_mistake(task["mistakeId"])))

    @router.get("/api/funnel")
    def get_learning_funnel(request: Request, learnerId: str | None = None) -> dict[str, Any]:
        learnerId = learner_for_request(request, learnerId)
        if engine is None:
            raise HTTPException(status_code=503, detail="漏斗聚合需要数据库连接")
        return build_funnel_snapshot(engine, learnerId)

    @router.get("/api/reviews")
    def list_reviews(request: Request, learnerId: str | None = None) -> dict[str, Any]:
        learnerId = learner_for_request(request, learnerId)
        items = review_store.list_for_learner(learnerId)
        for item in items:
            mistake = mistake_store.get(item["mistakeId"])
            item["mistake"] = {
                "chapter": mistake["chapter"], "knowledgePoint": mistake["knowledgePoint"],
                "prompt": mistake["questionPayload"]["question"]["prompt"],
            } if mistake else None
        return {
            "items": [student_review_task(review_policy_view(item, review_store.list_for_mistake(item["mistakeId"]))) for item in items],
            "serverTime": time.time(),
        }

    @router.get("/api/progress")
    def get_progress(request: Request, learnerId: str | None = None) -> dict[str, Any]:
        learnerId = learner_for_request(request, learnerId)
        mistakes = [item for item in mistake_store.list(learnerId) if item["status"] != "pending_confirmation"]
        tasks = review_store.list_for_learner(learnerId)
        now = time.time()
        completed = [t for t in tasks if t["status"] == "completed"]
        due = [t for t in tasks if t["status"] in {"scheduled", "ready"} and t["dueAt"] <= now]
        mastered = [m for m in mistakes if m["status"] == "mastered"]
        knowledge: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0, "mastered": 0})
        for item in mistakes:
            kp = knowledge[item["knowledgePoint"] or "未分类"]
            kp["total"] += 1
            kp["mastered"] += int(item["status"] == "mastered")
        funnel = build_funnel_snapshot(engine, learnerId) if engine is not None else {}
        return {
            "learnerId": learnerId, "totalMistakes": len(mistakes), "masteredCount": len(mastered),
            "masteryRate": round(len(mastered) / len(mistakes), 4) if mistakes else 0,
            "dueReviewCount": len(due), "completedReviewCount": len(completed),
            "reviewAccuracy": round(sum(t["assessment"] == "correct" for t in completed) / len(completed), 4) if completed else 0,
            "verificationAccuracy": funnel.get("verification", {}).get("passRate"),
            "reviewCompletionRate": funnel.get("review", {}).get("completionRate", round(len(completed) / len(tasks), 4) if tasks else None),
            "sameKnowledgePointReerrorRate": funnel.get("learningEffect", {}).get("sameKnowledgePointReerrorRate"),
            "knowledgePoints": [{"knowledgePoint": p, **c} for p, c in sorted(knowledge.items())],
        }

    @router.post("/api/reviews/{task_id}/start")
    def start_review(request: Request, task_id: str) -> dict[str, Any]:
        task = require_task(request, task_id)
        try:
            started = start_review_task(
                task_id=task_id, learner_id=task["learnerId"],
                mistake_store=mistake_store, review_store=review_store,
                variation_service=variation_service, now=time.time(),
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ReviewTaskStartConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        log_event("review.started", task_id=task_id, mistake_id=task["mistakeId"])
        return student_review_task(review_policy_view(started, review_store.list_for_mistake(task["mistakeId"])))

    @router.post("/api/reviews/{task_id}/answer")
    def answer_review(http_request: Request, task_id: str, request: VariationAnswerRequest) -> dict[str, Any]:
        task = require_task(http_request, task_id)
        response = {"content": request.content, "interactionResult": request.interactionResult}
        if task["status"] == "completed":
            if response != (task.get("response") or {}):
                raise HTTPException(status_code=409, detail="这项复习任务已提交其他答案")
            enriched = review_policy_view(task, review_store.list_for_mistake(task["mistakeId"]))
            return save_and_view(
                task, response=task.get("response") or {}, assessment=task.get("assessment") or "",
                feedback=task.get("feedback") or "", evidence=task.get("evaluationEvidence") or {},
                next_action=enriched["nextAction"],
            )
        if task["status"] != "ready" or not task["questionPayload"]:
            raise HTTPException(status_code=409, detail="请先开始尚未完成的复习任务")
        if not has_meaningful_answer(request.content, request.interactionResult):
            raise HTTPException(status_code=422, detail="请先输入或选择答案")
        result = evaluate_structured_answer(task["questionPayload"]["question"], request.content, request.interactionResult)
        if not result:
            raise HTTPException(status_code=422, detail="复习题缺少可确定判定的答案结构")
        evidence = result.get("evaluationEvidence") or {}
        history = review_store.list_for_mistake(task["mistakeId"])
        pending = {**task, "status": "completed", "response": response, "evaluationEvidence": evidence,
                   "assessment": result["assessment"], "feedback": result["reply"]}
        pending_view = review_policy_view(pending, [*history, pending])
        view = save_and_view(
            task, response=response, assessment=result["assessment"], feedback=result["reply"],
            evidence=evidence, next_action=pending_view["nextAction"],
        )
        log_event("review.completed", task_id=task_id, mistake_id=task["mistakeId"], assessment=result["assessment"])
        return view

    return router
