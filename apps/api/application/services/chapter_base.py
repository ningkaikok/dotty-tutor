"""Shared helpers and read/lookup base for source-grounded chapter courses.

Architectural boundary with ``courseware``:
- ``ChapterCourseBase`` and ``chapter_courses.py`` own immutable textbook source
  revisions (``sourceRevisions``), which ``CoursewareService`` reuses as its
  frozen source-of-truth layer.
- Legacy first-generation chapter AI draft authoring and discipline attempts are
  isolated in ``chapter_ai_generation.py`` and ``chapter_learning.py``.
"""

from __future__ import annotations

import copy
from functools import wraps
from typing import Any


def _serialize_chapter_mutation(method: Any) -> Any:
    """Hold a PostgreSQL advisory lock across every write in a chapter workflow."""
    @wraps(method)
    def serialized(self: Any, chapter_id: str, *args: Any, **kwargs: Any) -> Any:
        with self.store.chapter_lock(chapter_id):
            with self.store.atomic():
                return method(self, chapter_id, *args, **kwargs)
    return serialized


def _strip_answers(value: Any) -> Any:
    if isinstance(value, dict):
        projected = {
            key: _strip_answers(item)
            for key, item in value.items()
            if key not in {
                "answerSpec", "correctAnswer", "correctAnswers", "acceptedAnswers", "teacherVariants",
                "proposedVariants", "answerDraft", "rubric", "rubricDraft", "solution",
            }
        }
        if value.get("type") == "quiz" and isinstance(projected.get("payload"), dict):
            projected["payload"] = {key: item for key, item in projected["payload"].items() if key in {"questionId", "prompt"}}
        return projected
    if isinstance(value, list):
        return [_strip_answers(item) for item in value]
    return value


def _safe_runtime_audit(run: dict[str, Any]) -> dict[str, Any]:
    """Keep provider diagnostics without persisting prompt or credential-bearing data."""
    return {
        key: run[key]
        for key in ("requestedProvider", "provider", "model", "promptChars", "maxOutputTokens", "durationMs", "usage", "providerAttempts", "schemaFallback")
        if key in run
    }


def _evidence_options(source_revision_id: str | None, page_source: dict[str, Any]) -> list[dict[str, Any]]:
    page_number = page_source.get("page")
    return [
        {"sourceRevisionId": source_revision_id, "page": page_number,
         "sentenceId": sentence["sentenceId"], "quote": sentence["text"], "label": sentence["text"]}
        for sentence in page_source.get("sentences", [])
    ] + [
        {"sourceRevisionId": source_revision_id, "page": page_number,
         "regionId": region["regionId"], "quote": page_source.get("text", ""),
         "label": f"第 {page_number} 页图像区域"}
        for region in page_source.get("regions", []) if region.get("regionId")
    ]


def _ref_matches_page(
    reference: dict[str, Any], revision_id: Any, by_page: dict[Any, dict[str, Any]], *, require_locator: bool = True,
) -> bool:
    if reference.get("sourceRevisionId") != revision_id:
        return False
    page = by_page.get(reference.get("page"))
    if page is None:
        return False
    region_id = reference.get("regionId")
    sentence_id = reference.get("sentenceId")
    if region_id and region_id not in {region.get("regionId") for region in page.get("regions", [])}:
        return False
    sentence = next((item for item in page.get("sentences", []) if item.get("sentenceId") == sentence_id), None) if sentence_id else None
    if sentence_id and sentence is None:
        return False
    quote = reference.get("quote")
    if require_locator and not region_id and not sentence_id and not quote:
        return False
    if quote is not None and (quote or not require_locator):
        if not isinstance(quote, str):
            return False
        canonical_text = sentence.get("text", "") if sentence else page.get("text", "")
        if quote.strip() != canonical_text.strip() and quote.strip() not in canonical_text:
            return False
    return True


def _refs_resolve(references: list[dict[str, Any]], revision_id: str, pages: list[dict[str, Any]]) -> bool:
    if not references:
        return False
    by_page = {page["page"]: page for page in pages}
    return all(_ref_matches_page(reference, revision_id, by_page, require_locator=True) for reference in references)


def _validate_tutorial(lesson: dict[str, Any], source: dict[str, Any]) -> None:
    """Tutorial approval still requires every teaching block to resolve to its source."""
    blocks = lesson.get("blocks") or []
    teaching = [block for block in blocks if not block["id"].endswith("-scope")]
    if len(teaching) != 4 or (lesson.get("questionPayload") or {}).get("question"):
        raise ValueError("教程内容结构无效，请重新生成讲解草稿")
    for block in teaching:
        payload = block.get("payload") or {}
        if block.get("type") != "markdown" or not payload.get("markdown") or not _refs_resolve(
            payload.get("sourceRefs") or [], source["sourceRevisionId"], source["pages"],
        ):
            raise ValueError("教程讲解引用无法定位到当前来源，请重新生成")


class ChapterCourseBase:
    """Shared chapter lookups, version checks, and source revision projections."""

    def __init__(self, store: Any, jobs: Any = None, generation_runtime: Any = None) -> None:
        self.store = store
        self.jobs = jobs
        if generation_runtime is None:
            from infrastructure.runtime.model_runtime import runtime
            generation_runtime = runtime
        self.generation_runtime = generation_runtime

    def _require_chapter(self, chapter_id: str, *, detail: str = "章节不存在") -> dict[str, Any]:
        chapter = self.store.load_chapter(chapter_id)
        if not chapter or chapter.get("deletedAt"):
            raise LookupError(detail)
        return chapter

    @staticmethod
    def _require_version(chapter: dict[str, Any], expected_record_version: int | None) -> None:
        if expected_record_version is not None and expected_record_version != chapter.get("recordVersion"):
            raise ValueError("章节已被其他编辑更新，请刷新后重试")

    @staticmethod
    def _has_publication(chapter: dict[str, Any], publication_id: Any) -> bool:
        return publication_id in {item.get("publicationId") for item in chapter.get("publications", [])}

    @staticmethod
    def _source_revision(chapter: dict[str, Any], revision_id: Any) -> dict[str, Any] | None:
        return next((item for item in chapter["sourceRevisions"] if item["sourceRevisionId"] == revision_id), None)

    @classmethod
    def _revision_pages(cls, chapter: dict[str, Any], revision_id: Any) -> list[dict[str, Any]]:
        revision = cls._source_revision(chapter, revision_id)
        return [{"sourceRevisionId": revision_id, **page} for page in (revision or {}).get("pages", [])]

    @classmethod
    def _evidence_options_for_pages(
        cls, chapter: dict[str, Any], revision_id: Any, referenced_pages: set[Any],
    ) -> list[dict[str, Any]]:
        revision = cls._source_revision(chapter, revision_id)
        source_pages = [page for page in (revision or {}).get("pages", []) if page.get("page") in referenced_pages]
        return [option for page in source_pages for option in _evidence_options(revision_id, page)]

    def get(self, chapter_id: str) -> dict[str, Any]:
        chapter = self._require_chapter(chapter_id)
        result = copy.deepcopy(chapter)
        result.pop("aiGenerationRuns", None)
        lookup_job = getattr(self.jobs, "latest_for_payload", None)
        latest_job = lookup_job("chapter.lesson.generate", "chapterId", chapter_id) if callable(lookup_job) else None
        result["generationJobId"] = latest_job.get("jobId") if isinstance(latest_job, dict) else None
        for revision in result["sourceRevisions"]:
            for page in revision["pages"]:
                page["previewUrl"] = (
                    f"/api/chapters/{chapter_id}/sources/{revision['sourceRevisionId']}/pages/{page['page']}/preview"
                    if revision.get("sourceFileSha256") else None
                )
        merged = []
        for item in chapter.get("lessons", []):
            lesson = self.store.load_lesson(item["lessonId"]) or dict(item)
            lesson.update({key: value for key, value in item.items() if key in {"sourceRevisionId", "sourceLocator", "reviewIssues", "reviews"}})
            locator = lesson.get("sourceLocator") or {}
            question = (lesson.get("questionPayload") or {}).get("question") or {}
            referenced_pages = {reference.get("page") for reference in question.get("requiredEvidenceRefs", []) if isinstance(reference, dict)}
            referenced_pages.update(ref.get("page") for block in lesson.get("blocks", []) for ref in block.get("payload", {}).get("sourceRefs", []))
            referenced_pages.add(locator.get("page"))
            lesson["evidenceOptions"] = self._evidence_options_for_pages(chapter, lesson.get("sourceRevisionId"), referenced_pages)
            merged.append(lesson)
        result["lessons"] = merged
        return result

    def list(self) -> dict[str, Any]:
        chapters = [chapter for chapter in self.store.list_chapters() if not chapter.get("deletedAt")]
        for chapter in chapters:
            origin = chapter["sourceRevisions"][0]
            chapter["uploadId"] = origin.get("uploadId")
            chapter["pageStart"] = origin.get("pageStart")
        return {"items": [{key: value for key, value in item.items() if key not in {"sourceRevisions", "lessons", "publications"}} for item in chapters]}
