"""验收测试：原生多模态错题即拍即讲、自动确认护栏与单次多模态合并出题。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from application.services import lesson_generation
from infrastructure.runtime.model_runtime import ModelSelection
from mistake_recognition import build_mistake_recognizer, should_auto_confirm_mistake


class _FakeVisionRuntime:
    def __init__(self, output: dict[str, Any] | None = None, *, error: Exception | None = None, vision: bool = True) -> None:
        self.output = output or {}
        self.error = error
        self._vision = vision
        self.calls: list[dict[str, Any]] = []
        self.selection = ModelSelection("codex", "default")

    def supports_vision(self, selection: ModelSelection | None = None) -> bool:
        return self._vision

    def generate_json(
        self,
        prompt: str,
        schema: dict[str, Any],
        max_tokens: int = 1200,
        *,
        task: str | None = None,
        image_paths: list[Path] | None = None,
        **kwargs: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        self.calls.append({"prompt": prompt, "task": task, "image_paths": image_paths, "max_tokens": max_tokens})
        if self.error is not None:
            raise self.error
        return dict(self.output), {"provider": "codex", "model": "default", "fallback": False}


class SimplifiedAiWorkflowTests(unittest.TestCase):
    def test_user_mistake_photo_uses_direct_multimodal_and_skips_ocr_when_vision_available(self) -> None:
        ocr_called = False

        def unexpected_ocr(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            nonlocal ocr_called
            ocr_called = True
            return "fallback", {"provider": "pypdf", "imageUrls": []}

        def fake_generate(source: str) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
            return {"question": {"prompt": source}}, [], {"provider": "mock", "fallback": False}

        fake_runtime = _FakeVisionRuntime({
            "prompt": "解方程 $2x + 3 = 11$。",
            "questionType": "numeric",
            "subject": "数学",
            "gradeBand": "初中",
            "chapter": "一元一次方程",
            "knowledgePoint": "移项求解",
            "options": [],
            "correctAnswer": "4",
            "correctAnswers": ["4"],
            "givens": ["2x + 3 = 11"],
            "detectedStudentAnswer": "x = 7（移项时未变号）",
            "initialDiagnosis": "移项时把 +3 写成了 +3 而不是 -3，我们一起检查第一步。",
            "confidence": 0.94,
            "lessonSteps": [{"title": "移项", "text": "2x = 11 - 3", "speechText": "先移项"}],
            "guideCards": [{"stuckAt": "移项符号", "knowledge": ["移项求解"], "hint": "跨等号要变号", "question": "把 +3 移到右边后变成什么？"}],
        })
        recognizer = build_mistake_recognizer(
            resolve_ocr_text=unexpected_ocr,
            generate_lesson=fake_generate,
            build_content_blocks=lambda payload, src, refs: [{"type": "text", "text": src}],
            model_runtime=fake_runtime,
        )
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "mistake.jpg"
            image_path.write_bytes(b"\xff\xd8\xff\xd9")
            payload, guide_cards, ocr_run, model_run = recognizer(
                image_path, "", Path(tmp) / "assets", "/api/mistakes/m1/assets",
            )

        self.assertFalse(ocr_called)
        self.assertEqual(len(fake_runtime.calls), 1)
        self.assertEqual(fake_runtime.calls[0]["image_paths"], [image_path])
        self.assertEqual(ocr_run["provider"], "multimodal-vision")
        self.assertTrue(ocr_run["directMultimodal"])
        self.assertEqual(ocr_run["detectedStudentAnswer"], "x = 7（移项时未变号）")
        self.assertEqual(model_run["pipelineMode"], "direct-multimodal")
        self.assertEqual(payload["question"]["knowledgePoint"], "移项求解")
        self.assertEqual(len(guide_cards), 3)
        self.assertTrue(should_auto_confirm_mistake(payload, ocr_run, model_run))

    def test_user_mistake_photo_falls_back_to_ocr_when_vision_fails_and_blocks_low_confidence_auto_confirm(self) -> None:
        ocr_called = False

        def fallback_ocr(*args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
            nonlocal ocr_called
            ocr_called = True
            return "1. 求 $x+1=2$ 的解", {"provider": "pypdf", "imageUrls": []}

        def fake_generate(source: str) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
            return {"question": {"prompt": source}}, [], {"provider": "codex", "fallback": False}

        failing_runtime = _FakeVisionRuntime(error=RuntimeError("vision unavailable"))
        recognizer = build_mistake_recognizer(
            resolve_ocr_text=fallback_ocr,
            generate_lesson=fake_generate,
            build_content_blocks=lambda payload, src, refs: [],
            model_runtime=failing_runtime,
        )
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "blurry.jpg"
            image_path.write_bytes(b"\xff\xd8\xff\xd9")
            payload, _cards, ocr_run, model_run = recognizer(
                image_path, "", Path(tmp) / "assets", "/api/mistakes/m2/assets",
            )

        self.assertTrue(ocr_called)
        self.assertEqual(ocr_run["provider"], "pypdf")
        self.assertFalse(should_auto_confirm_mistake(payload, {"confidence": 0.4}, model_run))
        self.assertFalse(should_auto_confirm_mistake(payload, ocr_run, {"fallback": True}))

    def test_single_pass_multimodal_generation_preserves_sympy_veto(self) -> None:
        original_runtime = lesson_generation.runtime
        fake_runtime = _FakeVisionRuntime({
            "questionType": "numeric",
            "chapter": "方程",
            "knowledgePoint": "一元一次方程",
            "questionNumber": "1",
            "stem": "解方程 $x + 2 = 5$",
            "givens": ["x + 2 = 5"],
            "options": [],
            "correctAnswer": "4",
            "correctAnswers": ["4"],
            "sourceAnswer": "3",
            "verificationStatus": "verified",
            "conflicts": [],
            "confidence": 0.95,
            "lessonSteps": [{"title": "移项", "text": "x = 5 - 2", "speechText": "移项求解"}],
            "guideCards": [{"stuckAt": "移项", "knowledge": ["一元一次方程"], "hint": "两边减 2", "question": "5 减 2 等于几？"}],
        })
        lesson_generation.runtime = fake_runtime  # type: ignore[assignment]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                fig_path = Path(tmp) / "fig.png"
                fig_path.write_bytes(b"\x89PNG\r\n\x1a\n")
                payload, guide_cards, model_run = lesson_generation.generate_lesson_single_pass(
                    "1. 解方程 $x + 2 = 5$",
                    image_paths=[fig_path],
                )
        finally:
            lesson_generation.runtime = original_runtime

        self.assertEqual(len(fake_runtime.calls), 1)
        self.assertEqual(fake_runtime.calls[0]["image_paths"], [fig_path])
        self.assertEqual(model_run["pipelineMode"], "single-pass-multimodal")
        self.assertEqual(len(guide_cards), 3)
        # 确定性 SymPy 护栏必须否决模型错误自检（解答 4 vs 来源答案 3）
        self.assertEqual(payload["question"]["verification"]["status"], "conflict")
        self.assertTrue(payload["question"]["verification"]["needsHumanReview"])
        self.assertFalse(payload["question"]["verification"]["solverAgreement"])


if __name__ == "__main__":
    unittest.main()
