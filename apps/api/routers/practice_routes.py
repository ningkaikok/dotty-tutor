"""HTTP boundary for adaptive variation generation and assessment."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from answer_evaluator import evaluate_structured_answer
from auth_context import learner_for_request, require_owner
from domain.contracts.practice import VariationAnswerRequest
from domain.learning.mastery_policy import decide_next_action, resolve_policy
from domain.questions.student_view import student_review_task, student_variation_item
from observability import log_event
from routers.review_routes import review_policy_view
from routers.tutoring_routes import has_meaningful_answer


def _variation_policy(item: dict[str, Any]):
    question = (item.get("questionPayload") or {}).get("question") or {}
    try:
        return resolve_policy(
            question.get("objectiveType") or question.get("objective_type"),
            question.get("gateMode") or question.get("gate_mode"),
            question.get("policyVersion") or question.get("policy_version"),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=f"变式题策略无效：{error}") from error


def _mastery_view(variation_store: Any, item: dict[str, Any]) -> dict[str, Any]:
    policy = _variation_policy(item)
    attempts = [
        attempt for v in variation_store.list_for_mistake(item["mistakeId"])
        for attempt in variation_store.list_attempts(v["variationId"])
    ]
    eligible = [
        a for a in attempts
        if a.get("assessment") in {"correct", "incorrect"}
        and (a.get("evaluationEvidence") or {}).get("masteryEligible", True) is not False
    ]
    evidence_count = len(eligible)
    accuracy = sum(a.get("assessment") == "correct" for a in eligible) / evidence_count if evidence_count else 0.0
    latest = eligible[-1] if eligible else {}
    evidence = latest.get("evaluationEvidence") or {}
    refs = evidence.get("evidenceRefs") if isinstance(evidence.get("evidenceRefs"), list) else []
    decision = decide_next_action(
        policy, accuracy=accuracy, evidence_count=evidence_count,
        rubric_passed=evidence.get("rubricPassed"), confidence=evidence.get("confidence"),
        evidence_refs=refs, assessment=latest.get("assessment"), sequence_no=int(item.get("sequence") or 0),
    )
    return {
        **variation_store.mastery_summary(item["mistakeId"]),
        "requiredCorrect": 1 if policy.gate_mode == "legacy" else policy.quantitative_min_evidence,
        "answeredCount": evidence_count, "accuracy": accuracy, "evidenceCount": evidence_count,
        "mastered": decision["nextAction"] in {"advance", "test_out"},
        "policy": {
            "objectiveType": policy.objective_type, "gateMode": policy.gate_mode,
            "policyVersion": policy.policy_version, "profile": policy.profile,
        },
        "gate": decision["gate"], "nextAction": decision["nextAction"],
    }


def _with_mastery(item: dict[str, Any], mastery: dict[str, Any]) -> dict[str, Any]:
    item.update(mastery=mastery, policy=mastery["policy"], gate=mastery["gate"], nextAction=mastery["nextAction"])
    return item


def build_practice_router(
    *, mistake_store: Any, tutoring_store: Any, variation_store: Any, variation_service: Any, review_store: Any,
) -> APIRouter:
    router = APIRouter(tags=["practice"])

    def require_mistake(request: Request, mistake_id: str, learner_id: str | None) -> tuple[str, dict[str, Any]]:
        resolved = learner_for_request(request, learner_id)
        mistake = mistake_store.get(mistake_id)
        if not mistake:
            raise HTTPException(status_code=404, detail="错题不存在")
        if mistake["learnerId"] != resolved:
            raise HTTPException(status_code=403, detail="不能访问其他学生的错题")
        return resolved, mistake

    @router.get("/api/mistakes/{mistake_id}/variations")
    def list_variations(request: Request, mistake_id: str, learnerId: str | None = None) -> dict[str, Any]:
        require_mistake(request, mistake_id, learnerId)
        return {
            "items": [
                student_variation_item(_with_mastery(v, _mastery_view(variation_store, v)))
                for v in variation_store.list_for_mistake(mistake_id)
            ]
        }

    @router.get("/api/mistakes/{mistake_id}/evidence")
    def get_mistake_evidence(request: Request, mistake_id: str, learnerId: str | None = None) -> dict[str, Any]:
        resolved, mistake = require_mistake(request, mistake_id, learnerId)
        variations = []
        for v in variation_store.list_for_mistake(mistake_id):
            q = (v.get("questionPayload") or {}).get("question") or {}
            variations.append({
                "variationId": v["variationId"], "sequence": v["sequence"],
                "strategy": q.get("variationStrategy") or v["strategy"],
                "strategyVersion": q.get("variationStrategyVersion"),
                "target": q.get("variationTarget") or mistake.get("errorReason"),
                "attributionSource": v.get("attributionSource") or "unknown",
                "objective": q.get("variationObjective"),
                "level": q.get("variationLevel") or v["level"],
                "attempts": variation_store.list_attempts(v["variationId"]),
            })
        reviews = review_store.list_for_mistake(mistake_id)
        return {
            "mistakeId": mistake_id, "learnerId": resolved, "errorReason": mistake.get("errorReason"),
            "status": mistake["status"],
            "masteryTransition": "unmastered → mastered" if mistake["status"] == "mastered" else "unmastered",
            "variations": variations,
            "reviewTasks": [student_review_task(review_policy_view(r, reviews)) for r in reviews],
        }

    @router.post("/api/mistakes/{mistake_id}/variations")
    def create_variation(request: Request, mistake_id: str, learnerId: str | None = None) -> dict[str, Any]:
        resolved, mistake = require_mistake(request, mistake_id, learnerId)
        if mistake["status"] != "unmastered":
            raise HTTPException(status_code=409, detail="只有待掌握错题可以生成验证题")
        thread = tutoring_store.find_for_mistake(mistake_id, resolved)
        if not thread or thread["stage"] not in {"practice", "verify"}:
            raise HTTPException(status_code=409, detail="请先完成原题纠错，再开始变式练习")
        existing = variation_store.list_for_mistake(mistake_id)
        if existing:
            latest = existing[-1]
            if latest["status"] == "ready" or latest["assessment"] == "incorrect":
                log_event("variation.reused", mistake_id=mistake_id, variation_id=latest["variationId"],
                          reason="awaiting-answer-or-correction")
                return student_variation_item(_with_mastery(latest, _mastery_view(variation_store, latest)))
            if _mastery_view(variation_store, latest)["mastered"]:
                raise HTTPException(status_code=409, detail="这道错题已经完成掌握验证")
            sequence = int(latest.get("sequence") or len(existing)) + 1
        else:
            sequence = 1
        try:
            generated = variation_service.generate(mistake, sequence)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        item = variation_store.create(
            mistake_id=mistake_id, learner_id=resolved, strategy=generated["strategy"],
            level=generated["level"], question_payload=generated["questionPayload"],
            model_run=generated["modelRun"], attribution_source=generated.get("attributionSource", "unknown"),
        )
        log_event("variation.created", mistake_id=mistake_id, variation_id=item["variationId"],
                  strategy=item["strategy"], variation_level=item["level"])
        return student_variation_item(_with_mastery(item, _mastery_view(variation_store, item)))

    @router.post("/api/variations/{variation_id}/answer")
    def answer_variation(http_request: Request, variation_id: str, request: VariationAnswerRequest) -> dict[str, Any]:
        item = variation_store.get(variation_id)
        if not item:
            raise HTTPException(status_code=404, detail="变式题不存在")
        require_owner(http_request, item["learnerId"])
        existing_attempt = variation_store.get_attempt(request.attemptId) if request.attemptId else None
        if existing_attempt and existing_attempt["variationId"] != variation_id:
            raise HTTPException(status_code=409, detail="attemptId 已用于其他变式题")
        if item["status"] == "answered" and item["assessment"] == "correct":
            if existing_attempt and existing_attempt["variationId"] == variation_id:
                item.update(attemptId=existing_attempt["attemptId"], evaluationEvidence=existing_attempt["evaluationEvidence"],
                            reviewTasks=review_store.list_for_mistake(item["mistakeId"]))
                return student_variation_item(_with_mastery(item, _mastery_view(variation_store, item)))
            raise HTTPException(status_code=409, detail="这道验证题已经答对")
        if not has_meaningful_answer(request.content, request.interactionResult):
            raise HTTPException(status_code=422, detail="请先输入或选择答案")
        result = evaluate_structured_answer(item["questionPayload"]["question"], request.content, request.interactionResult)
        if not result:
            raise HTTPException(status_code=422, detail="这道变式题缺少可确定判定的答案结构，请重新生成")
        saved = variation_store.answer(
            variation_id, attempt_id=request.attemptId,
            response={"content": request.content, "interactionResult": request.interactionResult},
            assessment=result["assessment"], feedback=result["reply"],
            evaluation_evidence=result.get("evaluationEvidence"),
        )
        if not saved:
            raise HTTPException(status_code=409, detail="这道验证题已经答对")
        mastery = _mastery_view(variation_store, saved)
        thread = tutoring_store.find_for_mistake(item["mistakeId"], item["learnerId"])
        if (result["assessment"] == "correct" and mastery["nextAction"] in {"advance", "test_out"}
                and thread and thread["stage"] == "practice"):
            thread = tutoring_store.advance_stage(thread["threadId"], "verify", summary="变式题通过领域门槛，进入掌握验证")
        if mastery["nextAction"] in {"advance", "test_out"}:
            promoted = mistake_store.mark_mastered(item["mistakeId"])
            if not promoted:
                raise HTTPException(status_code=409, detail="错题状态已变化，请刷新后重试")
            log_event("mistake.mastered", mistake_id=item["mistakeId"], answered_count=mastery["answeredCount"])
            q = (item.get("questionPayload") or {}).get("question") or {}
            saved["reviewTasks"] = review_store.schedule(
                mistake_id=promoted["mistakeId"], learner_id=promoted["learnerId"], base_time=saved["answeredAt"],
                objective_type=q.get("objectiveType"), gate_mode=q.get("gateMode"), policy_version=q.get("policyVersion"),
                trigger_evidence_ref=(result.get("evaluationEvidence") or {}).get("evidenceRef"),
            )
        _with_mastery(saved, mastery)
        saved["tutorStage"] = thread["stage"] if thread else None
        log_event("variation.answered", mistake_id=item["mistakeId"], variation_id=variation_id, assessment=result["assessment"])
        return student_variation_item(saved)

    return router
