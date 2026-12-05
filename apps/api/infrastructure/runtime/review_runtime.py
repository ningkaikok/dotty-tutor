"""题目文字与视觉审核编排。

生成模型的职责是“产出候选题”，审核模型的职责是“对照 OCR 来源纠错”。两者故意使用
独立选择，避免小型本地生成模型同时充当自己的裁判；同一个审核模型会同时检查文字和题图，
避免文本审核与视觉审核给出互相矛盾的结论。模型审核之后仍会进入确定性质量门禁；
审核分数和 ``needsHumanReview`` 只是证据，不是允许发布的最终条件。
"""

from __future__ import annotations

import copy
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from infrastructure.runtime import selection_store
from infrastructure.runtime.contracts import (
    RuntimeConfigSnapshot,
    attach_runtime_config,
)
from infrastructure.runtime.model_runtime import Provider, runtime


def _normalize_review_math(value: str) -> str:
    """延迟调用题目规范化，避免 review_runtime 与 question_pipeline 循环导入。"""
    from domain.questions.pipeline import normalize_model_math_text

    return normalize_model_math_text(value)


TEXT_REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "corrected", "needs_review"]},
        "correctedPrompt": {"type": "string", "maxLength": 4000},
        "correctedGivens": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 200}},
        "correctedOptions": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 200}},
        "correctedLessonSteps": {
            "type": "array",
            "minItems": 4,
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string", "maxLength": 40},
                    "text": {"type": "string", "maxLength": 200},
                    "speechText": {"type": "string", "maxLength": 200},
                },
                "required": ["title", "text", "speechText"],
            },
        },
        "corrections": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "field": {"type": "string", "maxLength": 40},
                    "original": {"type": "string", "maxLength": 300},
                    "corrected": {"type": "string", "maxLength": 300},
                    "reason": {"type": "string", "maxLength": 200},
                },
                "required": ["field", "original", "corrected", "reason"],
            },
        },
        "issues": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 200}},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "needsHumanReview": {"type": "boolean"},
    },
    "required": [
        "verdict", "correctedPrompt", "correctedGivens", "correctedOptions",
        "correctedLessonSteps", "corrections", "issues", "confidence", "needsHumanReview",
    ],
}

VISION_REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "correctAnswer": {"type": "string", "maxLength": 100},
        "imageAssessments": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "index": {"type": "integer", "minimum": 0, "maximum": 20},
                    "belongsToQuestion": {"type": "boolean"},
                    "visualDescription": {"type": "string", "maxLength": 500},
                    "relevantFacts": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 160}},
                    "conflicts": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 160}},
                },
                "required": ["index", "belongsToQuestion", "visualDescription", "relevantFacts", "conflicts"],
            },
        },
        "issues": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 200}},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
        "needsHumanReview": {"type": "boolean"},
    },
    "required": ["correctAnswer", "imageAssessments", "issues", "confidence", "needsHumanReview"],
}


FONT_COMMAND = re.compile(r"\\(?:mathsf|textsf|mathtt|tt|mathrm|textrm|mathfrak)\s*\{\s*([^{}]*)\s*\}")
IMAGE_MARKDOWN = re.compile(r"!\[[^\]]*\]\([^\n)]+\)")
REVIEW_CONTEXT_CHARS = 6_000
FORMULA_ANOMALIES = (
    re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]"),
    re.compile(r"\\root\b", re.IGNORECASE),
    re.compile(r"\\from\b", re.IGNORECASE),
    re.compile(r"/\s*\\backslash\s*/"),
    re.compile(r"\\(?:mathsf|textsf|mathtt|tt)\b"),
    re.compile(r"(?<![A-Za-z])R(?![A-Za-z])"),
)
_MATH_CLEAN_RULES = (
    (re.compile(r"\\begin\s*\{?\s*array\s*\}?\s*\{?\s*([clr])\s*\}?"), r"\\begin{array}{\1}"),
    (re.compile(r"\\end\s*\{?\s*array\s*\}?"), r"\\end{array}"),
    (re.compile(r"(?<=\d)\s+(?=\d)"), ""),
    (re.compile(r"(?<=[A-Za-z])\s+(?=[A-Za-z])"), ""),
    (re.compile(r"/\s*/"), r"\\parallel "),
    (re.compile(r"\\sqrt\s*\{\s*([^{}]+?)\s*\}"), r"\\sqrt{\1}"),
    (re.compile(r"\\(?:mathrm|textrm|mathfrak)\s*\{?\s*([A-Za-z]+)\s*\}?"), r"\1"),
    (re.compile(r"(?<![A-Za-z\\])\{\s*([A-Za-z]{1,5})\s*\}"), r"\1"),
    (re.compile(r"\{\s*(=|\\bot|\\perp|\\parallel)\s*\}"), r"\1"),
    (re.compile(r"\s*~\s*"), " "),
    (re.compile(r"\s+,"), ","),
    (re.compile(r"[ \t]{2,}"), " "),
)


def normalize_ocr_question(text: str) -> str:
    """移除 MinerU 常见排版噪声，但不改写题意和数值。"""
    normalized = IMAGE_MARKDOWN.sub("", text).strip()
    for _ in range(4):
        updated = FONT_COMMAND.sub(lambda match: match.group(1).strip(), normalized)
        if updated == normalized:
            break
        normalized = updated

    def clean_math(match: re.Match[str]) -> str:
        value = match.group(1)
        for pattern, repl in _MATH_CLEAN_RULES:
            value = pattern.sub(repl, value)
        return f"${value.strip()}$"

    normalized = re.sub(r"\$([^$]+)\$", clean_math, normalized)
    # 仅修复两公式间的孤立 "R" 噪声（如 "$AB\\parallel DC$ R $AB=AD$"），避免误伤英文题干。
    normalized = re.sub(r"(\$[^$]+\$)\s+R\s+(?=\$)", r"\1，", normalized)
    normalized = re.sub(r"[ \t]+([，。；：！？])", r"\1", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _compact_prompt_text(value: str, limit: int = REVIEW_CONTEXT_CHARS) -> str:
    """Keep both ends of a long OCR block while bounding repeated review context."""
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    head = max(1, limit * 2 // 3)
    tail = max(1, limit - head)
    return f"{text[:head]}\n…（中间内容已裁剪）…\n{text[-tail:]}"


def formula_anomaly_score(text: str) -> int:
    return sum(len(pattern.findall(text)) for pattern in FORMULA_ANOMALIES)


def _apply_text_review(corrected: dict[str, Any], review_data: dict[str, Any]) -> None:
    question = corrected["question"]
    if review_data.get("correctedPrompt"):
        question["prompt"] = str(review_data["correctedPrompt"])[:4000]
    question["givens"] = [str(item)[:200] for item in review_data.get("correctedGivens", [])[:8]]
    question["options"] = [str(item)[:200] for item in review_data.get("correctedOptions", [])[:8]]
    reviewed_steps = review_data.get("correctedLessonSteps", [])
    if len(reviewed_steps) == 4:
        for index, step in enumerate(reviewed_steps):
            existing = corrected["lessonSteps"][index]
            existing.update({
                "title": str(step.get("title", existing["title"]))[:80],
                "text": _normalize_review_math(str(step.get("text", existing["text"]))[:700]),
                "speechText": _normalize_review_math(str(step.get("speechText", existing["speechText"]))[:700]),
            })


class ReviewRuntime:
    """协调文本审核、图片审核及视觉冲突后的二次修复。"""

    def __init__(self) -> None:
        stored = selection_store.load("review")
        self._text_provider: Provider = (stored or {}).get("provider") or os.getenv("REVIEW_PROVIDER", "codex")  # type: ignore[assignment]
        self._text_model = (stored or {}).get("model") or os.getenv("REVIEW_MODEL", "gpt-5.6-sol")
        self._selection_override: ContextVar[tuple[Provider, str] | None] = ContextVar(
            "review_selection_override", default=None,
        )

    @property
    def text_provider(self) -> Provider:
        """Return this queued-task context's reviewer or the process default."""
        override = self._selection_override.get()
        return override[0] if override else self._text_provider

    @text_provider.setter
    def text_provider(self, value: Provider) -> None:
        self._text_provider = value

    @property
    def text_model(self) -> str:
        override = self._selection_override.get()
        return override[1] if override else self._text_model

    @text_model.setter
    def text_model(self, value: str) -> None:
        self._text_model = value

    @contextmanager
    def use_selection(self, provider: str, model: str):
        """Pin review selection per task without mutating worker-wide configuration."""
        token = self._selection_override.set((provider, model))  # type: ignore[arg-type]
        try:
            yield
        finally:
            self._selection_override.reset(token)

    def _audit_run(
        self,
        run: dict[str, Any],
        *,
        schema: dict[str, Any],
        prompt: str,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Normalize successful and fallback model runs to the review runtime."""
        existing = run.get("config") if isinstance(run, dict) else None
        snapshot = (
            RuntimeConfigSnapshot.from_mapping({**existing, "runtime": "review"})
            if isinstance(existing, dict)
            else RuntimeConfigSnapshot.for_model(
                provider or self.text_provider,
                model or self.text_model,
                schema=schema,
                prompt=prompt,
                runtime="review",
                timeout=240.0,
            )
        )
        return attach_runtime_config(run, snapshot)

    def _fallback_run(self, *, schema: dict[str, Any], prompt: str, error: str | None = None, skipped: str | None = None) -> dict[str, Any]:
        run: dict[str, Any] = {
            "requestedProvider": self.text_provider,
            "provider": "none",
            "model": self.text_model,
            "fallback": skipped is None,
        }
        if error is not None:
            run["error"] = error
        if skipped is not None:
            run["skipped"] = skipped
        return self._audit_run(run, schema=schema, prompt=prompt)

    def catalog(self) -> dict[str, Any]:
        """返回统一审核模型目录，不改变题目生成模型。"""
        return {
            "selected": {"provider": self.text_provider, "model": self.text_model},
            "providers": runtime.providers(),
        }

    def select_text(self, provider: Provider, model: str) -> dict[str, Any]:
        """切换统一审核模型，并拒绝当前环境中不可用的选项。"""
        provider_info = next((item for item in runtime.providers() if item["id"] == provider), None)
        if not provider_info or not provider_info["available"]:
            raise ValueError(f"{provider} 当前不可用于审核")
        if model not in provider_info["models"]:
            raise ValueError(f"{provider} 中没有审核模型 {model}")
        self.text_provider = provider
        self.text_model = model
        selection_store.save("review", {"provider": provider, "model": model})
        return self.catalog()

    def review(
        self,
        payload: dict[str, Any],
        ocr_question_block: str,
        image_paths: list[Path],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        corrected = copy.deepcopy(payload)
        draft = json.dumps(payload, ensure_ascii=False)
        from domain.questions.pipeline import (
            audit_image_placeholders,
            protect_image_references,
            restore_image_placeholders,
        )

        protected_ocr, image_placeholder_context = protect_image_references(ocr_question_block)
        normalized_source = normalize_ocr_question(protected_ocr)
        placeholder_audits: list[dict[str, Any]] = []
        text_prompt = f"""
你是第二审校模型。逐项对照 OCR 原题与第一模型生成结果，系统性检查 OCR 错字、数字、运算符、上下标、根号、分数、角度、单位和公式，并检查四步讲解是否与原题一致。

规则：
1. 只修正能从 OCR 上下文明确确认的内容；不确定时保留原文并标记 needsHumanReview。
2. 不得把参考答案、其他题目或自行计算的答案加入题干。
3. correctedPrompt 必须是一道完整原题；correctedLessonSteps 必须恰好四步且不能与题意冲突。
4. corrections 逐条记录修改前后和理由；即使无需修改也返回完整字段。

OCR 原题：
---
{_compact_prompt_text(protected_ocr)}
---

去除 OCR 字体包装与常见排版噪声后的候选原题（优先参考其公式写法，但仍须核对语义）：
---
{_compact_prompt_text(normalized_source)}
---

第一模型结果：
{_compact_prompt_text(draft)}
""".strip()
        try:
            text_review, text_run = runtime.generate_json_as(
                self.text_provider, self.text_model, text_prompt, TEXT_REVIEW_SCHEMA, max_tokens=2200,
            )
            placeholder_audits.append(
                audit_image_placeholders(str(text_review.get("correctedPrompt", "")), image_placeholder_context)
            )
            text_review = restore_image_placeholders(text_review, image_placeholder_context)
            self._audit_run(text_run, schema=TEXT_REVIEW_SCHEMA, prompt=text_prompt)
            _apply_text_review(corrected, text_review)
            reviewed_prompt = str(corrected["question"].get("prompt", ""))
            if normalized_source and formula_anomaly_score(reviewed_prompt) > formula_anomaly_score(normalized_source):
                corrected["question"]["prompt"] = normalized_source[:4000]
                text_review.setdefault("corrections", []).append({
                    "field": "题干公式规范化",
                    "original": reviewed_prompt[:300],
                    "corrected": normalized_source[:300],
                    "reason": "第二模型输出仍含 OCR/LaTeX 异常，改用同一原题块的确定性规范化结果。",
                })
                text_review["verdict"] = "corrected"
        except Exception as error:
            text_review = {
                "verdict": "needs_review",
                "corrections": [],
                "issues": [f"文字审校模型不可用：{error}"],
                "confidence": 0,
                "needsHumanReview": True,
            }
            text_run = self._fallback_run(schema=TEXT_REVIEW_SCHEMA, prompt=text_prompt, error=str(error))
            placeholder_audits.append(audit_image_placeholders("", image_placeholder_context))

        vision_review: dict[str, Any]
        if image_paths:
            vision_prompt = f"""
你是多模态数学题图审校模型。图片按顺序编号 0..{len(image_paths) - 1}，文件名依次为：{[path.name for path in image_paths]}。
请真正观察每张图片，判断它是否属于下面这道题；描述图中的点、线、坐标、表格或数值，并指出与题干/讲解的冲突。
如果题干是选择题且图片按 A、B、C、D 顺序出现，请根据图片内容填写 correctAnswer（例如“(A)”）；不是选择题则填写空字符串。不要猜测图片外的信息。

题目与讲解：
{_compact_prompt_text(json.dumps(corrected, ensure_ascii=False))}
""".strip()
            try:
                vision_review, vision_run = runtime.generate_json_as(
                    self.text_provider, self.text_model, vision_prompt, VISION_REVIEW_SCHEMA,
                    max_tokens=1400, image_paths=image_paths,
                )
                self._audit_run(vision_run, schema=VISION_REVIEW_SCHEMA, prompt=vision_prompt)
            except Exception as error:
                vision_review = {
                    "correctAnswer": "",
                    "imageAssessments": [],
                    "issues": [f"视觉审校模型不可用：{error}"],
                    "confidence": 0,
                    "needsHumanReview": True,
                }
                vision_run = self._fallback_run(schema=VISION_REVIEW_SCHEMA, prompt=vision_prompt, error=str(error))
        else:
            vision_review = {
                "correctAnswer": "",
                "imageAssessments": [],
                "issues": [],
                "confidence": 100,
                "needsHumanReview": False,
            }
            vision_run = self._fallback_run(schema=VISION_REVIEW_SCHEMA, prompt="no-image-review", skipped="题目没有图片")

        assessments = vision_review.get("imageAssessments", [])
        if assessments:
            accepted_indexes = {
                int(item["index"])
                for item in assessments
                if item.get("belongsToQuestion") and isinstance(item.get("index"), int)
            }
            corrected["question"]["imageUrls"] = [
                url for index, url in enumerate(corrected["question"].get("imageUrls", []))
                if index in accepted_indexes
            ]
            corrected["question"]["visualContext"] = [
                {
                    "description": item.get("visualDescription", ""),
                    "facts": item.get("relevantFacts", []),
                    "conflicts": item.get("conflicts", []),
                }
                for item in assessments if item.get("belongsToQuestion")
            ]

        visual_conflicts = [str(c) for item in assessments for c in item.get("conflicts", []) if c]
        visual_issues = [str(issue) for issue in vision_review.get("issues", []) if issue]
        if image_paths and (visual_conflicts or visual_issues):
            repair_prompt = f"""
你是最终讲解修复模型。请根据题干、当前四步讲解和视觉审校事实，修复所有与图片不一致的讲解。

硬性要求：
1. correctedPrompt 必须原样保留当前完整题干，不要缩写或换题。
2. correctedLessonSteps 必须恰好四步，逐项对应当前题目和图片；选择题必须明确指出正确选项及理由。
3. 不要使用图片中不存在的点名、角平分线、三角形或计算步骤；不确定就标记 needsHumanReview。
4. 只输出 JSON，不输出 Markdown。

当前题目与讲解：
{_compact_prompt_text(protect_image_references(json.dumps(corrected, ensure_ascii=False))[0])}

视觉审校结果：
{_compact_prompt_text(json.dumps(vision_review, ensure_ascii=False))}

视觉冲突与问题：
{json.dumps(visual_conflicts + visual_issues, ensure_ascii=False)[:6000]}
""".strip()
            try:
                repaired_review, repair_run = runtime.generate_json_as(
                    self.text_provider, self.text_model, repair_prompt, TEXT_REVIEW_SCHEMA, max_tokens=2200,
                )
                placeholder_audits.append(
                    audit_image_placeholders(str(repaired_review.get("correctedPrompt", "")), image_placeholder_context)
                )
                repaired_review = restore_image_placeholders(repaired_review, image_placeholder_context)
                self._audit_run(repair_run, schema=TEXT_REVIEW_SCHEMA, prompt=repair_prompt)
                _apply_text_review(corrected, repaired_review)
                repaired_review["issues"] = list(repaired_review.get("issues", []))[:12]
                repaired_review["corrections"] = list(repaired_review.get("corrections", []))[:20]
                text_review = repaired_review
                text_run = {**text_run, "repairPass": True, "repairModel": repair_run}
            except Exception as error:
                text_review.setdefault("issues", []).append(f"视觉冲突后的讲解复修失败：{error}")
                text_review["needsHumanReview"] = True

        needs_human = bool(text_review.get("needsHumanReview") or vision_review.get("needsHumanReview"))
        review_run = {
            "status": "needs_review" if needs_human else "reviewed",
            "text": text_review,
            "vision": vision_review,
            "textModelRun": text_run,
            "visionModelRun": vision_run,
            "needsHumanReview": needs_human,
            "imagePlaceholderAudit": {
                "status": "ready" if all(a["status"] == "ready" for a in placeholder_audits) else "needs_review",
                "attempts": placeholder_audits,
                "errors": [err for a in placeholder_audits for err in a.get("errors", [])],
            },
        }
        self._audit_run(
            review_run, schema=TEXT_REVIEW_SCHEMA, prompt="review-orchestration",
            provider=self.text_provider, model=self.text_model,
        )
        corrected["review"] = review_run
        return corrected, review_run


runtime_reviewer = ReviewRuntime()
