"""Four-stage structured question generation pipeline with stage caching and SymPy checks."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from typing import Any

from application.services.lesson_normalization import (
    ALLOWED_QUESTION_TYPES,
    _build_verification,
    _normalized_answer_spec,
    _normalized_blanks,
    _normalized_guide_cards,
    _normalized_steps,
    _normalized_sub_questions,
    lesson_store,
    new_question_id,
    question_payload,
)
from application.services.stage_artifact_cache import StageArtifactCache
from application.services.staged_question_generation import normalize_stage
from domain.questions.exam_ir import first_question_ir
from domain.questions.ir import stage_cache_key
from domain.questions.pipeline import (
    audit_image_placeholders,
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
from domain.questions.staged_contracts import (
    QUESTION_EXTRACTION_SCHEMA,
    SOLUTION_SCHEMA,
    TUTOR_SCRIPT_SCHEMA,
    VERIFICATION_SCHEMA,
)
from domain.tutoring.checks import mock_model_run
from infrastructure.runtime.model_runtime import runtime
from prompts import CATALOG, freeze_prompts, prompt_identity, render_prompt

STAGE_VERSIONS = {
    "extraction": (CATALOG["generation.extraction"].version, "question-ir-v1"),
    "solution": (CATALOG["generation.solution"].version, "solution-ir-v1"),
    "verification": (CATALOG["generation.verification"].version, "verification-ir-v1"),
    "tutor-script": (CATALOG["generation.tutor-script"].version, "tutor-script-v1"),
}
STAGE_CACHE_LIMIT = 128
_stage_artifact_cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}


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


def _merge_stage_runs(stage_runs: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """把分阶段调用汇总成兼容前端的 modelRun，同时保留阶段审计。"""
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
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """执行“原题抽取 → 独立求解 → 核验 → 教学脚本”四阶段生成。"""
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
    if q_type not in ALLOWED_QUESTION_TYPES:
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
