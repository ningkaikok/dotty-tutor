"""错题图片识别适配层：优先原生多模态直读，失败或无视觉能力时无缝回退 OCR 管线。

原生多模态直读直接把原图交给具备视觉能力的模型，一次完成：
1. 读取印刷题干与公式；
2. 识别图片中的学生手写答案与初步错因；
3. 生成结构化题目、四步讲解和三层引导卡。

当当前模型不支持视觉（如纯文本模型或 Mock）或直读失败时，自动回退到原有的
MinerU/pypdf OCR + 教材出题管线，保持完全向后兼容。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from application.services.lesson_generation import (
    _normalized_answer_spec,
    _normalized_blanks,
    _normalized_guide_cards,
    _normalized_steps,
    new_question_id,
    question_payload,
)
from domain.questions.pipeline import (
    normalize_model_math_text,
    normalize_question_interaction,
)
from domain.questions.source import safe_string_list, safe_text
from observability import log_event

StageCheck = Callable[[str], None]

_ALLOWED_QUESTION_TYPES = {
    "choice", "multi-select", "true-false", "short-answer", "fill-blank", "numeric", "draw-line",
}

_MISTAKE_DIRECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "prompt": {"type": "string"},
        "questionType": {"type": "string"},
        "subject": {"type": "string"},
        "gradeBand": {"type": "string"},
        "chapter": {"type": "string"},
        "knowledgePoint": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
        "correctAnswer": {"type": "string"},
        "correctAnswers": {"type": "array", "items": {"type": "string"}},
        "givens": {"type": "array", "items": {"type": "string"}},
        "detectedStudentAnswer": {"type": "string"},
        "initialDiagnosis": {"type": "string"},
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
        "prompt", "questionType", "subject", "gradeBand", "chapter", "knowledgePoint",
        "options", "correctAnswer", "correctAnswers", "givens",
        "detectedStudentAnswer", "initialDiagnosis", "confidence",
        "lessonSteps", "guideCards",
    ],
    "additionalProperties": False,
}

_MISTAKE_DIRECT_PROMPT = (
    "请直接阅读这张错题照片，同时识别印刷原题和图片中学生的手写解答过程（如有）。\n"
    "要求：\n"
    "1. prompt：完整准确还原印刷题干，数学公式使用标准 LaTeX（行内用 $...$），不要把选项混在题干末尾。\n"
    "2. questionType：从 choice、multi-select、true-false、fill-blank、numeric、short-answer 中选最匹配的一项。\n"
    "3. subject / gradeBand / chapter / knowledgePoint：准确归类学科（如数学/英语/科学）、学段、章节与核心知识点。\n"
    "4. detectedStudentAnswer：如图片中存在学生手写过程或作答，简明抄录学生写的答案或关键错步；无手写内容则填空字符串。\n"
    "5. initialDiagnosis：结合原题与手写过程给出 1 句温和、具体的初步错因提示，供后续启发式辅导使用。\n"
    "6. confidence：0 到 1 之间的小数，表示你对题干与公式完整清晰的把握程度；图片模糊或被截断时给 0.6 以下。\n"
    "7. lessonSteps（4 步讲解）与 guideCards（3 层由浅入深的启发提示卡）：不要直接泄露最终答案给前两层提示。\n"
)


def should_auto_confirm_mistake(
    payload: dict[str, Any],
    ocr_run: dict[str, Any],
    model_run: dict[str, Any],
    *,
    has_manual_source_text: bool = False,
) -> bool:
    """判断一次错题识别是否满足“即拍即讲”自动确认护栏。

    只有题干有效、未触发模型回退且视觉置信度未显式偏低时，才跳过手工确认表单直接进入陪练；
    其余情况仍保留待确认状态，交给学生核对。
    """
    question = payload.get("question") if isinstance(payload, dict) else None
    prompt = str((question or {}).get("prompt") or "").strip()
    if not prompt or prompt.startswith("暂时无法生成题目"):
        return False
    if model_run.get("fallback"):
        return False
    confidence = ocr_run.get("confidence")
    if isinstance(confidence, (int, float)) and float(confidence) < 0.65 and not has_manual_source_text:
        return False
    return True


def _try_direct_multimodal_recognize(
    *,
    model_runtime: Any,
    source_path: Path,
    build_content_blocks: Callable[[dict[str, Any], str, list[str]], list[dict[str, Any]]],
    stage_check: StageCheck | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]] | None:
    if model_runtime is None or not source_path.is_file():
        return None
    supports_vision = getattr(model_runtime, "supports_vision", None)
    if not callable(supports_vision) or not supports_vision():
        return None
    if stage_check:
        stage_check("model_before")
    try:
        raw, model_run = model_runtime.generate_json(
            _MISTAKE_DIRECT_PROMPT,
            _MISTAKE_DIRECT_SCHEMA,
            max_tokens=1800,
            task="mistake.multimodal",
            image_paths=[source_path],
        )
    except Exception as error:  # noqa: BLE001
        log_event(
            "mistake.multimodal.fallback_to_ocr",
            level=30,
            error_type=type(error).__name__,
            error=str(error)[:240],
        )
        return None
    if stage_check:
        stage_check("model_after")
    prompt_text = normalize_model_math_text(safe_text(raw.get("prompt"), "", 4_000))
    if not prompt_text:
        return None
    q_type = safe_text(raw.get("questionType"), "short-answer", 30)
    if q_type not in _ALLOWED_QUESTION_TYPES:
        q_type = "short-answer"
    options = safe_string_list(raw.get("options"), [], 8)
    knowledge_point = safe_text(raw.get("knowledgePoint"), "分步推理", 120)
    question: dict[str, Any] = {
        "id": new_question_id("mistake-vlm", prompt_text),
        "questionType": q_type,
        "subject": safe_text(raw.get("subject"), "数学", 40),
        "gradeBand": safe_text(raw.get("gradeBand"), "初中", 40),
        "chapter": safe_text(raw.get("chapter"), "错题复习", 80),
        "knowledgePoint": knowledge_point,
        "questionNumber": "",
        "prompt": prompt_text,
        "correctAnswer": safe_text(raw.get("correctAnswer"), "", 120),
        "correctAnswers": safe_string_list(raw.get("correctAnswers"), [], 8),
        "selectionMode": "multiple" if q_type == "multi-select" else "single",
        "blanks": _normalized_blanks(raw),
        "answerSpec": _normalized_answer_spec(raw),
        "interaction": normalize_question_interaction(raw.get("interaction"), q_type),
        "givens": safe_string_list(raw.get("givens"), [], 8),
        "options": options,
        "imageUrls": [],
    }
    raw_confidence = raw.get("confidence")
    confidence = max(0.0, min(1.0, float(raw_confidence))) if isinstance(raw_confidence, (int, float)) else 0.85
    detected_student_answer = safe_text(raw.get("detectedStudentAnswer"), "", 1_000)
    initial_diagnosis = safe_text(raw.get("initialDiagnosis"), "", 500)
    model_run = {**model_run, "pipelineMode": "direct-multimodal"}
    payload = question_payload(question, _normalized_steps(raw, question), model_run)
    guide_cards = _normalized_guide_cards(raw, knowledge_point, question)
    question["contentBlocks"] = build_content_blocks(payload, prompt_text, [])
    ocr_run = {
        "provider": "multimodal-vision",
        "directMultimodal": True,
        "confidence": round(confidence, 3),
        "detectedStudentAnswer": detected_student_answer,
        "initialDiagnosis": initial_diagnosis,
        "imageUrls": [],
    }
    return payload, guide_cards, ocr_run, model_run


def build_mistake_recognizer(
    *,
    resolve_ocr_text: Callable[..., tuple[str, dict[str, Any]]],
    generate_lesson: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]],
    build_content_blocks: Callable[[dict[str, Any], str, list[str]], list[dict[str, Any]]],
    model_runtime: Any | None = None,
) -> Callable[[Path, str, Path, str], tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]]]:
    def recognize(
        source_path: Path,
        source_text: str,
        asset_dir: Path,
        asset_url_prefix: str,
        *,
        stage_check: StageCheck | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        if not source_text.strip():
            direct = _try_direct_multimodal_recognize(
                model_runtime=model_runtime,
                source_path=source_path,
                build_content_blocks=build_content_blocks,
                stage_check=stage_check,
            )
            if direct is not None:
                return direct

        if stage_check:
            stage_check("ocr_before")
        lesson_source, ocr_run = resolve_ocr_text(
            source_text,
            source_path=source_path,
            asset_dir=asset_dir,
            asset_url_prefix=asset_url_prefix,
        )
        if stage_check:
            stage_check("ocr_after")
            stage_check("model_before")
        payload, guide_cards, model_run = generate_lesson(lesson_source)
        if stage_check:
            stage_check("model_after")
        question = payload["question"]
        references = question.pop("imageReferences", [])
        available = {
            Path(url).name: url
            for url in ocr_run.get("imageUrls", [])
            if isinstance(url, str) and url.startswith("/api/mistakes/")
        }
        question["imageUrls"] = [
            available[Path(reference).name]
            for reference in references
            if Path(reference).name in available
        ]
        question["contentBlocks"] = build_content_blocks(payload, lesson_source, references)
        return payload, guide_cards, ocr_run, model_run

    return recognize
