"""独立于 HTTP 和上传路由的模型课程生成入口。

内部职责已拆分为三个模块：
- ``lesson_normalization.py``：载荷归一化、兜底构造、SymPy 核验合并与缓存
- ``lesson_staged_pipeline.py``：四阶段串行出题流水线与阶段缓存
- ``lesson_generation.py``：单次多模态合并出题、公开生成入口与班级个性化批量出题
"""

from __future__ import annotations

import copy
import os
import time
from pathlib import Path
from typing import Any

from application.services.legacy_question_adapter import project_question_ir
from application.services.lesson_normalization import (
    ALLOWED_QUESTION_TYPES,
    _build_verification,
    _fallback_lesson,
    _mock_variation_lesson,
    _normalized_answer_spec,
    _normalized_blanks,
    _normalized_guide_cards,
    _normalized_steps,
    _normalized_sub_questions,
    attach_question_source,
    generate_model_reply,
    lesson_store,
    new_question_id,
    question_payload,
    review_lesson_payload,
    tutor_engine,
)
from application.services.lesson_staged_pipeline import (
    STAGE_CACHE_LIMIT,
    STAGE_VERSIONS,
    _stage_artifact_cache,
    _staged_lesson,
    write_staged_prompt_artifact,
)
from domain.questions.contracts import (
    GUIDE_CARDS,
    PERSONALIZED_ASSIGNMENT_PROMPT_VERSION,
    PERSONALIZED_ASSIGNMENT_SCHEMA,
    PERSONALIZED_ASSIGNMENT_SCHEMA_VERSION,
    QUESTION,
)
from domain.questions.exam_ir import first_question_ir
from domain.questions.pipeline import (
    apply_question_quality_gate,
    audit_image_placeholders,
    build_personalized_assignment_prompt,
    clean_question_stem,
    normalize_model_math_text,
    normalize_question_interaction,
    protect_image_references,
    strip_choice_text_from_prompt,
)
from domain.questions.source import (
    safe_string_list,
    safe_text,
    select_complete_question_source,
)
from domain.tutoring.checks import mock_model_run
from infrastructure.runtime.model_runtime import runtime
from infrastructure.runtime.review_runtime import runtime_reviewer
from observability import log_event
from prompts import freeze_prompts

_ALLOWED_QUESTION_TYPES = ALLOWED_QUESTION_TYPES

SINGLE_PASS_LESSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questionType": {"type": "string"},
        "chapter": {"type": "string"},
        "knowledgePoint": {"type": "string"},
        "questionNumber": {"type": "string"},
        "stem": {"type": "string"},
        "givens": {"type": "array", "items": {"type": "string"}},
        "options": {"type": "array", "items": {"type": "string"}},
        "correctAnswer": {"type": "string"},
        "correctAnswers": {"type": "array", "items": {"type": "string"}},
        "sourceAnswer": {"type": "string"},
        "verificationStatus": {"type": "string"},
        "conflicts": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "lessonSteps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "text": {"type": "string"},
                    "speechText": {"type": "string"},
                },
                "required": ["title", "text", "speechText"],
                "additionalProperties": False,
            },
        },
        "guideCards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "stuckAt": {"type": "string"},
                    "knowledge": {"type": "array", "items": {"type": "string"}},
                    "hint": {"type": "string"},
                    "question": {"type": "string"},
                },
                "required": ["stuckAt", "knowledge", "hint", "question"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "questionType", "chapter", "knowledgePoint", "questionNumber", "stem",
        "givens", "options", "correctAnswer", "correctAnswers", "sourceAnswer",
        "verificationStatus", "conflicts", "confidence", "lessonSteps", "guideCards",
    ],
    "additionalProperties": False,
}


def _single_pass_enabled(explicit: bool | None) -> bool:
    if explicit is not None:
        return explicit
    return os.getenv("DOTTY_SINGLE_PASS_GENERATION", "0").strip() == "1"


def generate_lesson_single_pass(
    source: str,
    *,
    repair_errors: list[str] | None = None,
    asset_dir: Path | None = None,
    question_ir: dict[str, Any] | None = None,
    image_paths: list[Path] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """单次多模态合并生成：1 次结构化调用完成抽题、求解、自检与教案，再走 SymPy 确定性验算。"""
    selected_number, selected_source, selected_images = select_complete_question_source(source)
    effective_ir = copy.deepcopy(question_ir) if question_ir is not None else first_question_ir(
        selected_source or source, asset_dir=asset_dir,
    )
    effective_ir["number"] = selected_number or effective_ir.get("number", "")
    effective_ir["visualAssetIds"] = [Path(image).name for image in selected_images]
    protected_source, placeholder_context = protect_image_references(
        effective_ir.get("sourceText") or selected_source or source,
    )
    repair = (
        "\n上一轮确定性校验发现的问题（必须逐项修复）：\n" + "\n".join(f"- {str(err)[:180]}" for err in repair_errors[:8])
        if repair_errors
        else ""
    )
    prompt = (
        "请结合来源文本与附带的题目原图（如有），在一次结构化响应中完成原题提取、独立求解、来源核对与四步讲解。\n"
        "要求：\n"
        "1. 保留原文中的图片占位符（如 ⟦IMG_1⟧）与数量顺序，不得改写或杜撰题目条件。\n"
        "2. 若来源中出现参考答案，原样抄录到 sourceAnswer，与你的解答比对并在 verificationStatus 填 verified/needs_review/conflict。\n"
        "3. 输出 4 步讲解（lessonSteps）和 3 层启发式引导卡（guideCards）。\n"
        f"来源内容：\n{protected_source}{repair}"
    )
    valid_images = [path for path in (image_paths or []) if isinstance(path, Path) and path.is_file()]
    use_images = valid_images if (valid_images and runtime.supports_vision()) else None
    raw, run = runtime.generate_json(
        prompt,
        SINGLE_PASS_LESSON_SCHEMA,
        max_tokens=2200,
        task="generation.single_pass",
        image_paths=use_images,
    )
    q_type = safe_text(raw.get("questionType"), "short-answer", 30)
    if q_type not in ALLOWED_QUESTION_TYPES:
        q_type = "short-answer"
    options = safe_string_list(raw.get("options"), [], 8)
    verification = _build_verification(
        {
            "status": raw.get("verificationStatus") or "verified",
            "sourceAnswer": raw.get("sourceAnswer") or "",
            "conflicts": raw.get("conflicts") or [],
            "checks": ["single-pass-multimodal"],
            "confidence": raw.get("confidence", 0.9),
            "needsHumanReview": str(raw.get("verificationStatus") or "verified") != "verified",
        },
        raw,
    )
    question = {
        "id": new_question_id("singlepass", selected_source or source),
        "questionType": q_type,
        "chapter": safe_text(raw.get("chapter"), "教材练习", 80),
        "knowledgePoint": safe_text(raw.get("knowledgePoint"), "分步推理", 120),
        "questionNumber": selected_number or safe_text(raw.get("questionNumber"), "", 30),
        "prompt": normalize_model_math_text(
            strip_choice_text_from_prompt(clean_question_stem(selected_number, selected_source or source), options)
        ),
        "correctAnswer": safe_text(raw.get("correctAnswer"), "", 120),
        "correctAnswers": safe_string_list(raw.get("correctAnswers"), [], 8),
        "selectionMode": "multiple" if q_type == "multi-select" else "single",
        "blanks": _normalized_blanks(raw),
        "answerSpec": _normalized_answer_spec(raw),
        "interaction": normalize_question_interaction(raw.get("interaction"), q_type),
        "givens": safe_string_list(raw.get("givens"), [], 8),
        "options": options,
        "subQuestions": _normalized_sub_questions(raw),
        "imageReferences": selected_images,
        "sourceProvenance": {
            "sourceQuestionKey": effective_ir.get("sourceQuestionKey"),
            "sourcePages": effective_ir.get("sourcePages", []),
            "sourceBlockIds": effective_ir.get("sourceBlockIds", []),
            "visualAssetIds": effective_ir.get("visualAssetIds", []),
            "confidence": effective_ir.get("confidence", 0),
            "warnings": effective_ir.get("warnings", []),
            "diagnostics": effective_ir.get("diagnostics", {}),
            "sourceAnswerReference": effective_ir.get("sourceAnswerReference"),
            "sourceOrigin": effective_ir.get("sourceOrigin", "markdown-fallback"),
            "sourceBlocks": effective_ir.get("sourceBlocks", []),
            "version": "question-ir-v1",
        },
        "verification": verification,
    }
    single_run = {
        **run,
        "pipelineMode": "single-pass-multimodal" if use_images else "single-pass",
        "stages": [{
            "name": "single-pass",
            "provider": run.get("provider"),
            "model": run.get("model"),
            "fallback": bool(run.get("fallback")),
            "schemaVersion": "single-pass-v1",
            "imageCount": len(use_images or []),
        }],
        "imagePlaceholderAudit": audit_image_placeholders(str(raw.get("stem") or ""), placeholder_context),
    }
    payload = question_payload(question, _normalized_steps(raw, question), single_run)
    payload["stageArtifacts"] = {"single-pass": {"raw": copy.deepcopy(raw), "run": copy.deepcopy(single_run)}}
    cards = _normalized_guide_cards(raw, question["knowledgePoint"], question)
    lesson_store[question["id"]] = {"payload": payload, "guideCards": cards}
    return payload, cards, payload["modelRun"]


@freeze_prompts
def generate_question_from_ir(
    question_ir: dict[str, Any],
    *,
    asset_dir: Path | None = None,
    target_stage: str | None = None,
    prior_stage_artifacts: dict[str, dict[str, Any]] | None = None,
    repair_errors: list[str] | None = None,
    rerun_token: str | None = None,
    single_pass: bool | None = None,
    image_paths: list[Path] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """以 QuestionIR 为唯一来源事实生成题目；旧 ``generate_lesson`` 只是文本适配器。"""
    source = str(question_ir.get("sourceText") or question_ir.get("stem") or "").strip()
    if runtime.selection.provider == "mock":
        _number, selected_source, selected_images = select_complete_question_source(source)
        run = {
            **mock_model_run(),
            "synthetic": True,
            "syntheticKind": "source-preserving-preview",
            "syntheticNotice": "题干来自 OCR 来源；答案与讲解未由模型生成，发布前需要人工审核。",
        }
        payload, cards = _fallback_lesson(
            source,
            str(question_ir.get("number") or _number),
            selected_source or source,
            selected_images or [str(item) for item in question_ir.get("visualAssetIds", [])],
            run,
        )
        payload["modelRun"] = run
    elif target_stage is None and _single_pass_enabled(single_pass):
        try:
            payload, cards, run = generate_lesson_single_pass(
                source,
                repair_errors=repair_errors,
                asset_dir=asset_dir,
                question_ir=question_ir,
                image_paths=image_paths,
            )
        except Exception as error:  # noqa: BLE001
            log_event("model.single_pass.fallback_to_staged", level=30, error_type=type(error).__name__, error=str(error)[:240])
            payload, cards, run = _staged_lesson(
                source,
                repair_errors=repair_errors,
                asset_dir=asset_dir,
                target_stage=target_stage,
                prior_stage_artifacts=prior_stage_artifacts,
                question_ir=question_ir,
                rerun_token=rerun_token,
            )
    else:
        payload, cards, run = _staged_lesson(
            source,
            repair_errors=repair_errors,
            asset_dir=asset_dir,
            target_stage=target_stage,
            prior_stage_artifacts=prior_stage_artifacts,
            question_ir=question_ir,
            rerun_token=rerun_token,
        )
    payload["question"] = project_question_ir(question_ir, payload.get("question", {}))
    payload["question"]["sourceQuestionKey"] = question_ir.get("sourceQuestionKey") or payload["question"].get("sourceQuestionKey")
    lesson_store[payload["question"]["id"]] = {"payload": payload, "guideCards": cards}
    return payload, cards, run


@freeze_prompts
def generate_lesson(
    source_text: str,
    *,
    repair_errors: list[str] | None = None,
    asset_dir: Path | None = None,
    target_stage: str | None = None,
    prior_stage_artifacts: dict[str, dict[str, Any]] | None = None,
    rerun_token: str | None = None,
    single_pass: bool | None = None,
    image_paths: list[Path] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Generate one validated-shape lesson, optionally repairing known errors."""
    selection = runtime.selection
    started = time.perf_counter()
    log_event("model.generation.started", provider=selection.provider, model=selection.model)
    provided_source = source_text.strip()[:16_000]
    source = provided_source or f"{QUESTION['prompt']}\n已知条件：{'；'.join(QUESTION['givens'])}"
    selected_number, selected_source, selected_images = select_complete_question_source(source)
    if selected_number:
        source = selected_source

    if selection.provider == "mock":
        run = mock_model_run()
        payload, cards = (
            (question_payload(model_run=run), GUIDE_CARDS)
            if not provided_source
            else _fallback_lesson(source, selected_number, selected_source, selected_images, run)
        )
        lesson_store[payload["question"]["id"]] = {"payload": payload, "guideCards": cards}
        log_event("model.generation.completed", provider="mock", duration_ms=round((time.perf_counter() - started) * 1000, 1))
        return payload, cards, run

    try:
        if target_stage is None and _single_pass_enabled(single_pass):
            try:
                payload, cards, run = generate_lesson_single_pass(
                    source,
                    repair_errors=repair_errors,
                    asset_dir=asset_dir,
                    image_paths=image_paths,
                )
            except Exception as error:  # noqa: BLE001
                log_event("model.single_pass.fallback_to_staged", level=30, error_type=type(error).__name__, error=str(error)[:240])
                payload, cards, run = _staged_lesson(
                    source,
                    repair_errors=repair_errors,
                    asset_dir=asset_dir,
                    target_stage=target_stage,
                    prior_stage_artifacts=prior_stage_artifacts,
                    rerun_token=rerun_token,
                )
        else:
            payload, cards, run = _staged_lesson(
                source,
                repair_errors=repair_errors,
                asset_dir=asset_dir,
                target_stage=target_stage,
                prior_stage_artifacts=prior_stage_artifacts,
                rerun_token=rerun_token,
            )
    except Exception as error:
        run = mock_model_run(selection.provider, str(error))
        payload, cards = _fallback_lesson(source, selected_number, selected_source, selected_images, run)
        lesson_store[payload["question"]["id"]] = {"payload": payload, "guideCards": cards}
        log_event(
            "model.generation.failed",
            level=40, provider=selection.provider, model=selection.model,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            fallback=True, error_type=type(error).__name__, error=str(error)[:300], exc_info=True,
        )
        return payload, cards, run
    log_event(
        "model.generation.completed",
        provider=run.get("provider"), model=run.get("model"),
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
        question_type=payload["question"].get("questionType"),
    )
    return payload, cards, run


class PersonalizedLessonGenerationError(ValueError):
    """The batch generator failed closed and produced no assignable lessons."""


def _has_deterministic_answer(question: dict[str, Any]) -> bool:
    q_type = question.get("questionType")
    if q_type in {"choice", "multi-select"}:
        return bool(question.get("correctAnswers"))
    if q_type == "true-false":
        return str(question.get("correctAnswer") or "") in {"正确", "错误", "true", "false"}
    if q_type == "fill-blank":
        blanks = question.get("blanks")
        return bool(blanks) and all(item.get("correctAnswers") for item in blanks if isinstance(item, dict))
    if q_type == "numeric":
        spec = question.get("answerSpec")
        return bool(question.get("correctAnswer") or (isinstance(spec, dict) and (spec.get("expected") or spec.get("accepted"))))
    return False


def generate_personalized_lessons(
    context: dict[str, Any], question_count: int, *, model_runtime: Any = runtime,
) -> list[dict[str, Any]]:
    """Generate a whole-class batch once and reject unsafe model output."""
    if not 1 <= question_count <= 5:
        raise PersonalizedLessonGenerationError("题目数量必须在 1 到 5 之间")
    try:
        raw, run = model_runtime.generate_json(
            build_personalized_assignment_prompt(context, question_count),
            PERSONALIZED_ASSIGNMENT_SCHEMA,
            max_tokens=2_800,
        )
    except Exception as error:  # noqa: BLE001
        raise PersonalizedLessonGenerationError("个性化作业模型不可用") from error
    if not isinstance(raw, dict) or not isinstance(raw.get("questions"), list):
        raise PersonalizedLessonGenerationError("个性化作业结果结构不完整")
    if not isinstance(run, dict) or run.get("fallback") or run.get("provider") in {"mock", "deterministic"}:
        raise PersonalizedLessonGenerationError("个性化作业不接受模型回退结果")
    if len(raw["questions"]) != question_count:
        raise PersonalizedLessonGenerationError("模型返回的题目数量不符合请求")
    goals_by_key = {str(item.get("planningTopicKey")): item for item in context.get("goals", [])}
    source_prompts = {str(item.get("prompt") or "").strip().casefold() for item in context.get("sourceExamples", [])}
    results: list[dict[str, Any]] = []
    for index, item in enumerate(raw["questions"], start=1):
        if not isinstance(item, dict) or item.get("planningTopicKey") not in goals_by_key:
            raise PersonalizedLessonGenerationError("模型引用了计划之外的主题")
        lesson = item.get("lesson")
        if not isinstance(lesson, dict):
            raise PersonalizedLessonGenerationError("模型返回的 lesson 不完整")
        q_type = str(lesson.get("questionType") or "")
        prompt_text = str(lesson.get("prompt") or "").strip()
        if not prompt_text or q_type not in {"choice", "multi-select", "true-false", "fill-blank", "numeric"}:
            raise PersonalizedLessonGenerationError("个性化题目缺少可判题结构")
        if prompt_text.casefold() in source_prompts:
            raise PersonalizedLessonGenerationError("个性化题目复制了来源题")
        lesson_id = new_question_id("personalized", f"{item['planningTopicKey']}:{prompt_text}:{index}")
        question = {
            "id": lesson_id,
            "questionType": q_type,
            "chapter": safe_text(lesson.get("chapter"), "班级个性化作业", 80),
            "knowledgePoint": safe_text(lesson.get("knowledgePoint"), item["planningTopicKey"], 120),
            "questionNumber": str(lesson.get("questionNumber") or index),
            "prompt": normalize_model_math_text(prompt_text),
            "correctAnswer": safe_text(lesson.get("correctAnswer"), "", 120),
            "correctAnswers": safe_string_list(lesson.get("correctAnswers"), [], 6),
            "selectionMode": "multiple" if q_type == "multi-select" else "single",
            "blanks": _normalized_blanks(lesson),
            "answerSpec": _normalized_answer_spec(lesson),
            "interaction": normalize_question_interaction(lesson.get("interaction"), q_type),
            "givens": safe_string_list(lesson.get("givens"), [], 5),
            "options": safe_string_list(lesson.get("options"), [], 6),
            "imageReferences": [],
            "subQuestions": [],
        }
        if not _has_deterministic_answer(question):
            raise PersonalizedLessonGenerationError("个性化题目答案不完整")
        payload = question_payload(question, _normalized_steps(lesson, question), run)
        cards = _normalized_guide_cards(lesson, question["knowledgePoint"], question)
        if apply_question_quality_gate(payload, prompt_text, []).get("status") != "ready":
            raise PersonalizedLessonGenerationError("个性化题目未通过质量门禁")
        metadata = {
            "sourcePlanId": context["sourcePlanId"],
            "sourcePublicationId": context["sourcePublicationId"],
            "planningTopicKey": item["planningTopicKey"],
            "evidenceRefs": list(goals_by_key[item["planningTopicKey"]].get("evidenceRefs", [])),
            "promptVersion": PERSONALIZED_ASSIGNMENT_PROMPT_VERSION,
            "schemaVersion": PERSONALIZED_ASSIGNMENT_SCHEMA_VERSION,
            "difficulty": str(lesson.get("difficulty") or "按班级证据调整"),
        }
        question["personalization"] = metadata
        payload["personalization"] = metadata
        results.append({
            "lessonId": lesson_id,
            "title": f"个性化练习 · {question['knowledgePoint']}",
            "questionPayload": payload,
            "guideCards": cards,
            "metadata": metadata,
        })
    return results


def generate_variation_lesson(
    source_text: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Generate a deterministically gradable variation lesson (mock-safe in demo mode)."""
    if runtime.selection.provider == "mock":
        run = mock_model_run()
        payload, cards = _mock_variation_lesson(source_text, run)
        lesson_store[payload["question"]["id"]] = {"payload": payload, "guideCards": cards}
        return payload, cards, run
    return generate_lesson(source_text)


__all__ = [
    "PersonalizedLessonGenerationError",
    "SINGLE_PASS_LESSON_SCHEMA",
    "STAGE_CACHE_LIMIT",
    "STAGE_VERSIONS",
    "_stage_artifact_cache",
    "attach_question_source",
    "generate_lesson",
    "generate_lesson_single_pass",
    "generate_model_reply",
    "generate_personalized_lessons",
    "generate_question_from_ir",
    "generate_variation_lesson",
    "lesson_store",
    "new_question_id",
    "question_payload",
    "review_lesson_payload",
    "runtime",
    "runtime_reviewer",
    "tutor_engine",
    "write_staged_prompt_artifact",
]
