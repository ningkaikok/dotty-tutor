"""Lesson payload normalization, fallback construction, verification, and caching."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from application.services.legacy_question_adapter import project_question_ir
from application.services.tutor_engine import TutorEngine
from domain.questions.answer_solver import (
    check_answer_agreement,
    extract_solution_answer_text,
)
from domain.questions.contracts import (
    CANVAS_ACTIONS,
    GUIDE_CARDS,
    LESSON_STEPS,
    QUESTION,
    HelpRequest,
    TutorReply,
)
from domain.questions.ir import bounded_confidence
from domain.questions.pipeline import (
    clean_question_stem,
    normalize_model_math_text,
    normalize_text_choices_from_source,
    strip_choice_text_from_prompt,
)
from domain.questions.source import (
    safe_string_list,
    safe_text,
    select_complete_question_source,
)
from domain.tutoring.checks import (
    generic_guide_cards,
    is_geometry_question,
    mock_model_run,
    normalize_guide_cards,
)
from infrastructure.runtime.model_runtime import runtime
from infrastructure.runtime.review_runtime import runtime_reviewer

lesson_store: dict[str, dict[str, Any]] = {}
ALLOWED_QUESTION_TYPES = {"choice", "multi-select", "true-false", "short-answer", "fill-blank", "numeric", "draw-line"}


def new_question_id(prefix: str, source: str) -> str:
    """为每次生成分配新的修订 ID。"""
    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{source_hash}-{uuid.uuid4().hex[:8]}"


def question_payload(
    question: dict[str, Any] | None = None,
    lesson_steps: list[dict[str, Any]] | None = None,
    model_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the stable frontend envelope used by live and Mock generation."""
    return {
        "question": question or QUESTION,
        "lessonSteps": lesson_steps or LESSON_STEPS,
        "architecture": {
            "input": "scanned textbook page",
            "stored": "question + answer + guide cards",
            "runtime": "student input + selected guide_context",
        },
        "modelRun": model_run or mock_model_run(),
    }


def _non_negative_tolerance(raw: dict[str, Any]) -> float:
    try:
        return max(0.0, float(raw.get("tolerance", 0) or 0))
    except (TypeError, ValueError):
        return 0.0


def _normalized_blanks(generated: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(generated.get("blanks"), list):
        return []
    return [
        {
            "id": safe_text(raw.get("id"), f"blank-{index}", 24),
            "label": safe_text(raw.get("label"), f"第 {index} 空", 30),
            "answerType": safe_text(raw.get("answerType"), "text", 20),
            "correctAnswers": safe_string_list(raw.get("correctAnswers"), [], 6),
            "tolerance": _non_negative_tolerance(raw),
            "unit": safe_text(raw.get("unit"), "", 20),
        }
        for index, raw in enumerate(generated["blanks"][:8], start=1)
        if isinstance(raw, dict)
    ]


def _normalized_answer_spec(generated: dict[str, Any]) -> dict[str, Any] | None:
    raw = generated.get("answerSpec")
    if not isinstance(raw, dict):
        return None
    return {
        "answerType": safe_text(raw.get("answerType"), "numeric", 20),
        "expected": safe_text(raw.get("expected"), "", 120),
        "accepted": safe_string_list(raw.get("accepted"), [], 6),
        "tolerance": _non_negative_tolerance(raw),
        "unit": safe_text(raw.get("unit"), "", 20),
    }


def _normalized_sub_questions(generated: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize optional multi-part questions without inventing answer keys."""
    raw_parts = generated.get("subQuestions")
    if not isinstance(raw_parts, list):
        return []
    parts: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_parts[:12], start=1):
        if not isinstance(raw, dict):
            continue
        raw_eval = raw.get("evaluation")
        evaluation: dict[str, Any] = raw_eval if isinstance(raw_eval, dict) else {}
        mode = evaluation.get("mode") if evaluation.get("mode") in {"deterministic", "tutor"} else "tutor"
        q_type = safe_text(raw.get("questionType"), "short-answer", 30)
        part: dict[str, Any] = {
            "id": safe_text(raw.get("id"), f"sub-question-{index}", 40),
            "label": safe_text(raw.get("label"), f"（{index}）", 20),
            "prompt": normalize_model_math_text(safe_text(raw.get("prompt"), "请完成这一小问。", 800)),
            "questionType": q_type if q_type in ALLOWED_QUESTION_TYPES else "short-answer",
            "evaluation": {"mode": mode, "reason": safe_text(evaluation.get("reason"), "", 160) or None},
            "options": safe_string_list(raw.get("options"), [], 6),
            "correctAnswer": safe_text(raw.get("correctAnswer"), "", 120) or None if mode == "deterministic" else None,
            "correctAnswers": safe_string_list(raw.get("correctAnswers"), [], 6) or None if mode == "deterministic" else None,
            "blanks": _normalized_blanks(raw) or None if mode == "deterministic" else None,
            "answerSpec": _normalized_answer_spec(raw) if mode == "deterministic" else None,
            "interaction": raw.get("interaction") if isinstance(raw.get("interaction"), dict) else None,
            "contentBlocks": raw.get("contentBlocks") if isinstance(raw.get("contentBlocks"), list) else [],
        }
        parts.append(part)
    return parts


def _normalized_steps(generated: dict[str, Any], question: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    raw_steps_val = generated.get("lessonSteps")
    raw_steps: list[Any] = raw_steps_val if isinstance(raw_steps_val, list) else []
    is_geo = is_geometry_question(question)
    steps: list[dict[str, Any]] = []
    for index in range(4):
        raw = raw_steps[index] if index < len(raw_steps) and isinstance(raw_steps[index], dict) else {}
        steps.append({
            "id": f"model-step-{index + 1}",
            "title": safe_text(raw.get("title"), f"第 {index + 1} 步", 80),
            "text": normalize_model_math_text(safe_text(raw.get("text"), "根据题目条件继续推理。", 700)),
            "speechText": normalize_model_math_text(safe_text(raw.get("speechText"), "我们继续看下一步。", 700)),
            "action": CANVAS_ACTIONS[index] if is_geo else "show-base",
        })
    return steps


def _normalized_guide_cards(
    generated: dict[str, Any], knowledge_point: str, question: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    raw_cards_val = generated.get("guideCards")
    raw_cards: list[Any] = raw_cards_val if isinstance(raw_cards_val, list) else []
    is_geo = is_geometry_question(question)
    cards: list[dict[str, Any]] = []
    for index in range(3):
        raw = raw_cards[index] if index < len(raw_cards) and isinstance(raw_cards[index], dict) else {}
        cards.append({
            "level": index,
            "stuckAt": safe_text(raw.get("stuckAt"), "需要把题目条件转化为下一步操作。", 300),
            "knowledge": safe_string_list(raw.get("knowledge"), [knowledge_point]),
            "hint": safe_text(raw.get("hint"), "先圈出题目明确给出的量，再判断当前能进行哪一步。", 500),
            "question": safe_text(raw.get("question"), "根据已知条件，你现在可以先写出什么关系？", 500),
            "canvasAction": CANVAS_ACTIONS[min(index + 1, 3)] if is_geo else "show-base",
        })
    return normalize_guide_cards(cards, question)


def _fallback_lesson(
    source: str,
    selected_number: str,
    selected_source: str,
    selected_images: list[str],
    model_run: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """在模型不可用时保留 OCR 原题，而不是返回内置几何演示题。"""
    prompt = clean_question_stem(selected_number, selected_source) if selected_number else source[:4_000]
    question = {
        "id": new_question_id("fallback", source),
        "questionType": "short-answer",
        "chapter": "教材练习",
        "knowledgePoint": "待确认知识点",
        "questionNumber": selected_number,
        "prompt": normalize_model_math_text(prompt or "暂时无法生成题目，请重新尝试。"),
        "correctAnswer": "",
        "correctAnswers": [],
        "selectionMode": "single",
        "blanks": [],
        "answerSpec": None,
        "interaction": {"type": "none", "instruction": "", "points": [], "requiredConnections": []},
        "givens": [],
        "options": [""],
        "imageReferences": selected_images,
    }
    payload = question_payload(question, _normalized_steps({}, question), model_run)
    normalize_text_choices_from_source(payload, selected_source or source)
    payload["question"]["prompt"] = normalize_model_math_text(
        strip_choice_text_from_prompt(payload["question"]["prompt"], payload["question"].get("options", []))
    )
    if len(payload["question"].get("options", [])) >= 2:
        payload["question"]["questionType"] = "choice"
    return payload, generic_guide_cards(payload["question"])


_MOCK_VARIATION_BANK: tuple[dict[str, Any], ...] = (
    {
        "prompt": "【变式巩固】解一元一次方程 $x + 5 = 12$，移项并化简后 $x$ 的值是多少？",
        "options": ["$x = 17$", "$x = 7$", "$x = -7$", "$x = 5$"],
        "correctAnswer": "B",
        "explanation": "移项要变号：把左边的 $+5$ 移到右边变为 $-5$，所以 $x = 12 - 5 = 7$。",
    },
    {
        "prompt": "【变式巩固】解一元一次方程 $x - 4 = 9$，下列移项与结果正确的是哪一项？",
        "options": ["$x = 9 - 4 = 5$", "$x = 9 + 4 = 13$", "$x = 4 - 9 = -5$", "$x = -13$"],
        "correctAnswer": "B",
        "explanation": "把左边的 $-4$ 移到等号右边要变号为 $+4$，得到 $x = 9 + 4 = 13$。",
    },
    {
        "prompt": "【变式巩固】若 $2x - 3 = 7$，先移项再把系数化为 $1$，方程的解是？",
        "options": ["$x = 2$", "$x = 5$", "$x = 4$", "$x = 10$"],
        "correctAnswer": "B",
        "explanation": "先移项得 $2x = 7 + 3 = 10$，两边同除以 $2$ 得到 $x = 5$。",
    },
)


def _mock_variation_lesson(
    source: str,
    model_run: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """在 mock 模式下生成可确定性判题的变式巩固题，打通无 API Key 演示闭环。"""
    digest = hashlib.sha1(source.encode("utf-8")).digest()
    item = _MOCK_VARIATION_BANK[digest[0] % len(_MOCK_VARIATION_BANK)]
    correct = item["correctAnswer"]
    question = {
        "id": new_question_id("mock-variation", source),
        "questionType": "choice",
        "chapter": "巩固变式",
        "knowledgePoint": "一次方程",
        "questionNumber": "",
        "prompt": item["prompt"],
        "correctAnswer": correct,
        "correctAnswers": [correct],
        "selectionMode": "single",
        "blanks": [],
        "answerSpec": {
            "kind": "choice",
            "expected": correct,
            "choices": list(item["options"]),
        },
        "interaction": {"type": "none", "instruction": "", "points": [], "requiredConnections": []},
        "givens": [],
        "options": list(item["options"]),
    }
    steps = _normalized_steps(
        {"lessonSteps": [{"title": "移项并验算", "text": item["explanation"]}]},
        question,
    )
    payload = question_payload(question, steps, model_run)
    return payload, generic_guide_cards(payload["question"])


def _build_verification(raw_verification: dict[str, Any], raw_solution: dict[str, Any]) -> dict[str, Any]:
    """把核验阶段的模型输出与确定性符号核对结果合并成持久化的 verification 结构。"""
    solver_check = check_answer_agreement(
        extract_solution_answer_text(raw_solution), raw_verification.get("sourceAnswer"),
    )
    status = safe_text(raw_verification.get("status"), "needs_review", 20)
    conflicts = safe_string_list(raw_verification.get("conflicts"), [], 12)
    needs_human_review = bool(raw_verification.get("needsHumanReview", True))
    if solver_check["status"] == "disagree":
        status = "conflict"
        needs_human_review = True
        conflicts = (conflicts + [
            f"确定性符号核验：解答“{solver_check['candidate']}”与来源答案“{solver_check['reference']}”不一致"
        ])[:12]
    return {
        "status": status,
        "solverAgreement": solver_check["status"] == "agree",
        "solverCheck": solver_check,
        "sourceAnswer": safe_text(raw_verification.get("sourceAnswer"), "", 160),
        "conflicts": conflicts,
        "checks": safe_string_list(raw_verification.get("checks"), [], 12),
        "confidence": bounded_confidence(raw_verification.get("confidence")),
        "needsHumanReview": needs_human_review,
    }


def attach_question_source(
    payload: dict[str, Any],
    batch: dict[str, Any],
    ocr_run: dict[str, Any],
    source_image_references: list[str],
) -> None:
    """Attach source lineage without leaking images from adjacent questions."""
    question = payload["question"]
    question["sourceBatchId"] = batch["id"]
    provenance = question.get("sourceProvenance")
    provenance_pages = provenance.get("sourcePages") if isinstance(provenance, dict) else None
    if isinstance(provenance_pages, list) and provenance_pages:
        question["sourcePages"] = {"start": min(int(p) for p in provenance_pages), "end": max(int(p) for p in provenance_pages)}
    else:
        question["sourcePages"] = {"start": ocr_run.get("startPage", batch["startPage"]), "end": ocr_run.get("endPage", batch["endPage"])}
    if isinstance(provenance, dict):
        question["sourceBlockIds"] = list(provenance.get("sourceBlockIds") or [])
        question["visualAssetIds"] = list(provenance.get("visualAssetIds") or [])
    question["sourceArtifactUrl"] = ocr_run.get("sourceArtifactUrl")
    question["promptArtifactUrl"] = ocr_run.get("promptArtifactUrl")
    question.pop("imageReferences", None)
    available_by_name = {
        Path(url).name: url
        for url in ocr_run.get("imageUrls", [])
        if isinstance(url, str) and url.startswith("/api/uploads/")
    }
    question["imageUrls"] = [
        available_by_name[Path(ref).name]
        for ref in source_image_references
        if Path(ref).name in available_by_name
    ]


def review_lesson_payload(
    payload: dict[str, Any],
    lesson_source: str,
    asset_dir: Path | list[Path],
    guide_cards: list[dict[str, Any]],
    question_ir: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the review adapter and refresh the in-process lesson cache."""
    _number, question_block, _images = select_complete_question_source(lesson_source)
    image_paths = asset_dir if isinstance(asset_dir, list) else [
        asset_dir / Path(url).name
        for url in payload["question"].get("imageUrls", [])
        if (asset_dir / Path(url).name).is_file()
    ]
    reviewed_payload, review_run = runtime_reviewer.review(payload, question_block, image_paths)
    if question_ir is not None:
        reviewed_payload["question"] = project_question_ir(question_ir, reviewed_payload.get("question", {}))
    lesson_store[reviewed_payload["question"]["id"]] = {"payload": reviewed_payload, "guideCards": guide_cards}
    return reviewed_payload, review_run


tutor_engine = TutorEngine(lesson_store=lesson_store, runtime=runtime, guide_cards=GUIDE_CARDS)


def generate_model_reply(request: HelpRequest) -> TutorReply:
    """Generate one tutoring turn from cached lesson context."""
    return tutor_engine.reply(request)
