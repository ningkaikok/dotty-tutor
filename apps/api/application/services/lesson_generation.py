"""独立于 HTTP 和上传路由的模型课程生成能力。

函数只接收文本/字典并返回可序列化数据。与 ``app.py`` 分离后，模型行为无需构造分块上传请求即可测试，
也能被未来的后台 Worker 直接复用。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from application.services.legacy_question_adapter import project_question_ir
from application.services.stage_artifact_cache import StageArtifactCache
from application.services.staged_question_generation import normalize_stage
from application.services.tutor_engine import TutorEngine
from domain.questions.answer_solver import (
    check_answer_agreement,
    extract_solution_answer_text,
)
from domain.questions.contracts import (
    CANVAS_ACTIONS,
    GUIDE_CARDS,
    LESSON_STEPS,
    PERSONALIZED_ASSIGNMENT_PROMPT_VERSION,
    PERSONALIZED_ASSIGNMENT_SCHEMA,
    PERSONALIZED_ASSIGNMENT_SCHEMA_VERSION,
    QUESTION,
    HelpRequest,
    TutorReply,
)
from domain.questions.exam_ir import first_question_ir
from domain.questions.ir import bounded_confidence, stage_cache_key
from domain.questions.pipeline import (
    apply_question_quality_gate,
    audit_image_placeholders,
    build_personalized_assignment_prompt,
    clean_question_stem,
    normalize_model_math_text,
    normalize_question_interaction,
    normalize_text_choices_from_source,
    protect_image_references,
    strip_choice_text_from_prompt,
)
from domain.questions.source import (
    safe_string_list,
    safe_text,
    select_complete_question_source,
)
from domain.questions.staged_contracts import (
    QUESTION_EXTRACTION_SCHEMA,
    SOLUTION_SCHEMA,
    TUTOR_SCRIPT_SCHEMA,
    VERIFICATION_SCHEMA,
)
from domain.tutoring.checks import (
    generic_guide_cards,
    is_geometry_question,
    mock_model_run,
    normalize_guide_cards,
)
from infrastructure.runtime.model_runtime import runtime
from infrastructure.runtime.review_runtime import runtime_reviewer
from observability import log_event
from prompts import CATALOG, freeze_prompts, prompt_identity, render_prompt

lesson_store: dict[str, dict[str, Any]] = {}

STAGE_VERSIONS = {
    "extraction": (CATALOG["generation.extraction"].version, "question-ir-v1"),
    "solution": (CATALOG["generation.solution"].version, "solution-ir-v1"),
    "verification": (CATALOG["generation.verification"].version, "verification-ir-v1"),
    "tutor-script": (CATALOG["generation.tutor-script"].version, "tutor-script-v1"),
}
STAGE_CACHE_LIMIT = 128
_ALLOWED_QUESTION_TYPES = {"choice", "multi-select", "true-false", "short-answer", "fill-blank", "numeric", "draw-line"}
_stage_artifact_cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}


def new_question_id(prefix: str, source: str) -> str:
    """为每次生成分配新的修订 ID。"""
    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{source_hash}-{uuid.uuid4().hex[:8]}"


def question_payload(
    question: dict[str, Any] | None = None,
    lesson_steps: list[dict[str, Any]] | None = None,
    model_run: dict[str, Any] | None = None,
) -> dict:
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
            "questionType": q_type if q_type in _ALLOWED_QUESTION_TYPES else "short-answer",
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


def _stage_prompt(stage: str, question_ir: dict[str, Any], *, repair_errors: list[str] | None = None) -> str:
    """为每个模型阶段构造独立提示词，只暴露该阶段需要的上下文。"""
    prompt_ir = {k: v for k, v in question_ir.items() if k != "sourceBlocks"}
    source = str(question_ir.get("sourceText") or question_ir.get("stem") or "").strip()
    repair = (
        "\n上一轮确定性校验发现的问题：\n" + "\n".join(f"- {str(err)[:180]}" for err in repair_errors[:8])
        if repair_errors
        else ""
    )
    if stage == "extraction":
        return render_prompt(
            "generation.extraction",
            source_block_ids=question_ir.get("sourceBlockIds", []),
            visual_asset_ids=question_ir.get("visualAssetIds", []),
            source=source,
            repair=repair,
        ).strip()
    return render_prompt(
        f"generation.{stage}",
        question_ir=json.dumps(prompt_ir, ensure_ascii=False),
        repair=repair,
    ).strip()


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


def _merge_stage_runs(stage_runs: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """把三次调用汇总成兼容旧前端的 modelRun，同时保留阶段审计。"""
    last = dict(stage_runs[-1][1]) if stage_runs else mock_model_run()
    for _name, candidate in reversed(stage_runs):
        if not candidate.get("skipped") and candidate.get("provider") != "gate":
            last = dict(candidate)
            break
    last["stages"] = [
        {
            "name": name,
            "provider": run.get("provider"),
            "model": run.get("model"),
            "fallback": bool(run.get("fallback")),
            "promptVersion": (run.get("promptTemplates") or [{}])[0].get("version"),
            "schemaVersion": STAGE_VERSIONS[name][1],
            "promptTemplates": run.get("promptTemplates", []),
            "cacheKey": run.get("cacheKey"),
            "cacheHit": bool(run.get("cacheHit")),
        }
        for name, run in stage_runs
    ]
    last["fallback"] = any(bool(run.get("fallback")) for _, run in stage_runs)
    return last


def _staged_lesson(
    source: str,
    *,
    repair_errors: list[str] | None = None,
    asset_dir: Path | None = None,
    target_stage: str | None = None,
    prior_stage_artifacts: dict[str, dict[str, Any]] | None = None,
    question_ir: dict[str, Any] | None = None,
    rerun_token: str | None = None,
) -> tuple[dict, list[dict[str, Any]], dict[str, Any]]:
    """执行“原题抽取 → 独立求解 → 教学脚本”三阶段生成。"""
    selection = runtime.selection
    selected_number, selected_source, selected_images = select_complete_question_source(source)
    question_ir = copy.deepcopy(question_ir) if question_ir is not None else first_question_ir(
        selected_source or source, asset_dir=asset_dir,
    )
    question_ir["number"] = selected_number or question_ir.get("number", "")
    question_ir["visualAssetIds"] = [Path(image).name for image in selected_images]
    protected_source, placeholder_context = protect_image_references(question_ir.get("sourceText") or selected_source or source)
    question_ir["sourceText"] = protected_source

    stage_runs: list[tuple[str, dict[str, Any]]] = []
    stage_raws: dict[str, dict[str, Any]] = {}
    stage_artifacts: dict[str, dict[str, Any]] = {}
    stage_names = list(STAGE_VERSIONS)
    target_index = -1 if target_stage is None else stage_names.index(normalize_stage(target_stage))
    effective_rerun_token = rerun_token or (uuid.uuid4().hex if target_index >= 0 else "")
    disk_cache = StageArtifactCache(asset_dir) if asset_dir is not None else None
    source_stable_id = str(question_ir.get("sourceStableId") or question_ir.get("sourceQuestionKey") or "source")

    for stage_index, (name, schema, max_tokens) in enumerate((
        ("extraction", QUESTION_EXTRACTION_SCHEMA, 1100),
        ("solution", SOLUTION_SCHEMA, 1300),
        ("verification", VERIFICATION_SCHEMA, 900),
        ("tutor-script", TUTOR_SCRIPT_SCHEMA, 1500),
    )):
        prompt_ir = dict(question_ir)
        if name == "extraction":
            prompt_ir["sourceText"] = protected_source
        elif name == "solution":
            prompt_ir["extraction"] = stage_raws.get("extraction", {})
        elif name == "verification":
            prompt_ir.update({"extraction": stage_raws.get("extraction", {}), "solution": stage_raws.get("solution", {})})
        else:
            prompt_ir.update({
                "solution": stage_raws.get("solution", {}),
                "extraction": stage_raws.get("extraction", {}),
                "verification": stage_raws.get("verification", {}),
            })
        stage_prompt = _stage_prompt(name, prompt_ir, repair_errors=repair_errors)
        cache_key = stage_cache_key(
            name,
            stage_prompt,
            provider=selection.provider,
            model=selection.model,
            prompt_version=prompt_identity(f"generation.{name}")["version"],
            schema_version=STAGE_VERSIONS[name][1],
            rerun_token=effective_rerun_token if target_index >= 0 and stage_index >= target_index else "",
        )
        if target_index >= 0 and stage_index < target_index:
            cached_prior = (prior_stage_artifacts or {}).get(name)
            if not cached_prior or not isinstance(cached_prior.get("raw"), dict):
                raise ValueError(f"缺少 {name} 阶段产物，无法只重跑 {target_stage}")
            raw = copy.deepcopy(cached_prior["raw"])
            prior_run = cached_prior.get("run") or {}
            run = {
                "provider": "artifact", "model": "stored", "fallback": False,
                "cacheHit": True, "stageReused": True,
                "promptTemplates": copy.deepcopy(prior_run.get("promptTemplates") or []),
            }
        else:
            forced = target_index >= 0 and stage_index >= target_index
            cached = _stage_artifact_cache.get(cache_key) if not repair_errors and not forced else None
            if cached is None and disk_cache is not None and not repair_errors and not forced:
                disk_value = disk_cache.load(source_stable_id, name, cache_key)
                if disk_value and isinstance(disk_value.get("raw"), dict):
                    cached = (disk_value["raw"], disk_value.get("run") or {})
            if cached is not None:
                raw, run = copy.deepcopy(cached[0]), copy.deepcopy(cached[1])
                run["cacheHit"] = True
            elif name == "tutor-script" and stage_raws.get("verification", {}).get("status") != "verified":
                raw = {"lessonSteps": [], "guideCards": [], "schemaVersion": "tutor-script-v1"}
                run = {"provider": "gate", "model": "verification", "fallback": False, "skipped": True, "blockedBy": "verification"}
            else:
                raw, run = runtime.generate_json(stage_prompt, schema, max_tokens=max_tokens)
                run["promptTemplates"] = [prompt_identity(f"generation.{name}")]
                if not run.get("fallback") and not repair_errors:
                    _stage_artifact_cache[cache_key] = (copy.deepcopy(raw), copy.deepcopy(run))
                    if disk_cache is not None:
                        disk_cache.save(source_stable_id, name, cache_key, {"raw": copy.deepcopy(raw), "run": copy.deepcopy(run)})
                    if len(_stage_artifact_cache) > STAGE_CACHE_LIMIT:
                        del _stage_artifact_cache[next(iter(_stage_artifact_cache))]
        run = {**run, "cacheKey": cache_key}
        stage_runs.append((name, run))
        stage_artifacts[name] = {"raw": copy.deepcopy(raw), "run": copy.deepcopy(run), "cacheKey": cache_key}
        stage_raws[name] = raw
        if name == "extraction" and isinstance(raw, dict) and ("lessonSteps" in raw or ("prompt" in raw and "stem" not in raw)):
            legacy_type = safe_text(raw.get("questionType"), "short-answer", 30)
            legacy_question = {
                "id": new_question_id("generated", selected_source or source),
                "questionType": legacy_type,
                "chapter": safe_text(raw.get("chapter"), "教材练习", 80),
                "knowledgePoint": safe_text(raw.get("knowledgePoint"), "分步推理", 120),
                "questionNumber": selected_number,
                "prompt": normalize_model_math_text(safe_text(raw.get("prompt"), question_ir.get("stem") or source, 4_000)),
                "correctAnswer": safe_text(raw.get("correctAnswer"), "", 120),
                "correctAnswers": safe_string_list(raw.get("correctAnswers"), [], 8),
                "selectionMode": "single",
                "blanks": _normalized_blanks(raw),
                "answerSpec": _normalized_answer_spec(raw),
                "interaction": normalize_question_interaction(raw.get("interaction"), legacy_type),
                "givens": safe_string_list(raw.get("givens"), [], 8),
                "options": safe_string_list(raw.get("options"), [], 8),
                "subQuestions": _normalized_sub_questions(raw),
                "imageReferences": selected_images,
                "sourceProvenance": question_ir.get("sourceProvenance", {}),
            }
            legacy_run = {
                **run,
                "stages": [{"name": "legacy", "provider": run.get("provider"), "model": run.get("model"), "fallback": bool(run.get("fallback"))}],
                "imagePlaceholderAudit": audit_image_placeholders(str(raw.get("prompt") or ""), placeholder_context),
            }
            payload = question_payload(legacy_question, _normalized_steps(raw, legacy_question), legacy_run)
            payload["stageArtifacts"] = {"extraction": {"raw": copy.deepcopy(raw), "run": copy.deepcopy(run)}}
            cards = _normalized_guide_cards(raw, legacy_question["knowledgePoint"], legacy_question)
            lesson_store[legacy_question["id"]] = {"payload": payload, "guideCards": cards}
            return payload, cards, payload["modelRun"]

    raw_extraction = stage_raws.get("extraction", {})
    raw_solution = stage_raws.get("solution", {})
    raw_verification = stage_raws.get("verification", {})
    raw_script = stage_raws.get("tutor-script", {})
    q_type = safe_text(raw_solution.get("questionType"), safe_text(raw_extraction.get("questionType"), "short-answer", 30), 30)
    if q_type not in _ALLOWED_QUESTION_TYPES:
        q_type = "short-answer"
    options = safe_string_list(raw_extraction.get("options"), [], 8) or safe_string_list(raw_solution.get("options"), [], 8)
    question = {
        "id": new_question_id("generated", selected_source or source),
        "questionType": q_type,
        "chapter": safe_text(raw_extraction.get("chapter"), safe_text(raw_solution.get("chapter"), "教材练习", 80), 80),
        "knowledgePoint": safe_text(raw_solution.get("knowledgePoint"), safe_text(raw_extraction.get("knowledgePoint"), "分步推理", 120), 120),
        "questionNumber": selected_number or safe_text(raw_extraction.get("questionNumber"), "", 30),
        "prompt": normalize_model_math_text(strip_choice_text_from_prompt(clean_question_stem(selected_number, selected_source or source), options)),
        "correctAnswer": safe_text(raw_solution.get("correctAnswer"), "", 120),
        "correctAnswers": safe_string_list(raw_solution.get("correctAnswers"), [], 8),
        "selectionMode": "multiple" if q_type == "multi-select" else "single",
        "blanks": _normalized_blanks(raw_solution),
        "answerSpec": _normalized_answer_spec(raw_solution),
        "interaction": normalize_question_interaction(raw_solution.get("interaction"), q_type),
        "givens": safe_string_list(raw_extraction.get("givens"), [], 8),
        "options": options,
        "subQuestions": _normalized_sub_questions(raw_extraction),
        "imageReferences": selected_images,
        "sourceProvenance": {
            "sourceQuestionKey": question_ir.get("sourceQuestionKey"),
            "sourcePages": question_ir.get("sourcePages", []),
            "sourceBlockIds": question_ir.get("sourceBlockIds", []),
            "visualAssetIds": question_ir.get("visualAssetIds", []),
            "confidence": question_ir.get("confidence", 0),
            "warnings": question_ir.get("warnings", []),
            "diagnostics": question_ir.get("diagnostics", {}),
            "sourceAnswerReference": question_ir.get("sourceAnswerReference"),
            "sourceOrigin": question_ir.get("sourceOrigin", "markdown-fallback"),
            "sourceBlocks": question_ir.get("sourceBlocks", []),
            "version": "question-ir-v1",
        },
        "verification": _build_verification(raw_verification, raw_solution),
    }
    payload = question_payload(question, _normalized_steps(raw_script, question), _merge_stage_runs(stage_runs))
    payload["stageArtifacts"] = stage_artifacts
    payload["modelRun"]["imagePlaceholderAudit"] = audit_image_placeholders(
        str(raw_extraction.get("stem") or raw_extraction.get("prompt") or raw_script.get("stem") or raw_script.get("prompt") or ""),
        placeholder_context,
    )
    cards = _normalized_guide_cards(raw_script, question["knowledgePoint"], question)
    lesson_store[question["id"]] = {"payload": payload, "guideCards": cards}
    return payload, cards, payload["modelRun"]


@freeze_prompts
def write_staged_prompt_artifact(asset_dir: Path, question_sources: list[tuple[str, str, list[str]]]) -> Path:
    """写入本次实际使用的四阶段提示词，避免审计文件继续展示旧单提示词。"""
    asset_dir.mkdir(parents=True, exist_ok=True)
    sections = [
        "# OCR 后分阶段模型提示词\n",
        "> OCR 不使用自然语言提示词；以下是本次题块的阶段提示词基线，后续阶段运行时会追加前一阶段结构化结果。\n",
        "> 阶段版本：" + ", ".join(f"`{name}:{prompt_identity(f'generation.{name}')['version']}`" for name in STAGE_VERSIONS) + "\n",
    ]
    for index, (number, block, images) in enumerate(question_sources, start=1):
        question_ir = first_question_ir(block)
        question_ir["number"] = number
        question_ir["visualAssetIds"] = [Path(image).name for image in images]
        question_ir["sourceText"] = protect_image_references(block)[0]
        sections.append(f"\n## 第 {number or index} 题\n")
        for stage in STAGE_VERSIONS:
            sections.append(f"\n### {stage}\n\n```text\n{_stage_prompt(stage, question_ir)}\n```\n")
    path = asset_dir / "model-prompt.md"
    path.write_text("\n".join(sections), encoding="utf-8")
    return path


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
) -> tuple[dict, list[dict[str, Any]], dict[str, Any]]:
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
    if q_type not in _ALLOWED_QUESTION_TYPES:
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
) -> tuple[dict, list[dict[str, Any]], dict[str, Any]]:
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
) -> tuple[dict, list[dict[str, Any]], dict[str, Any]]:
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
