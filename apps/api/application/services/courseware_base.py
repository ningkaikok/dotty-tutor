"""Shared infrastructure and validation primitives for courseware orchestration."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager, nullcontext
from typing import Any

from domain.contracts.courseware import CoursewareSourceRef
from domain.courseware.batches import owns_document
from domain.courseware.profiles import CoursewareProfileRegistry, courseware_profiles
from domain.courseware.quality import source_readiness_issues
from infrastructure.runtime.model_runtime import ModelRuntime
from infrastructure.runtime.model_runtime import runtime as generation_runtime
from persistence.courseware_store import CoursewareStore
from prompts import CATALOG, PromptTemplate

WHOLE_BOOK_AUDIT_KEYS = (
    "wholeBookPageDispositions",
    "wholeBookPageBudget",
    "wholeBookSourceRevisionId",
    "wholeBookSourceFileSha256",
    "wholeBookGeneratedPageCount",
)


class CoursewareServiceBase:
    """Common source verification, locking, reference validation, and audit helpers."""

    def __init__(
        self,
        *,
        store: CoursewareStore,
        chapters: Any,
        jobs: Any,
        runtime: ModelRuntime | None = None,
        prompt_store: Any | None = None,
        profiles: CoursewareProfileRegistry = courseware_profiles,
    ) -> None:
        self.store = store
        self.chapters = chapters
        self.jobs = jobs
        self.runtime = runtime or generation_runtime
        self.prompt_store = prompt_store
        self.profiles = profiles
        self.automation: Any | None = None

    def list_profiles(self) -> dict[str, Any]:
        return {"items": [
            {"subjectId": item.subject_id, "label": item.label}
            for item in self.profiles.list_profiles()
        ]}

    @staticmethod
    def _source(chapter: dict[str, Any]) -> dict[str, Any]:
        revisions = chapter.get("sourceRevisions") or []
        if not revisions:
            raise ValueError("教材章节没有已保存的来源修订")
        return revisions[-1]

    def _chapter(
        self, chapter_id: str, *, subject: str | None = None, lock: bool = False,
        verify_source_file: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        chapter = self.store.load_chapter(chapter_id, lock=lock)
        if not chapter or chapter.get("deletedAt"):
            raise LookupError("教材章节不存在")
        if chapter.get("teachingMode") != "tutorial":
            raise ValueError("试卷和练习章节不能创建教材讲解课件")
        self.profiles.get(str(chapter.get("subject") or ""))
        if subject is not None and subject != chapter.get("subject"):
            raise ValueError("课件学科必须与教材章节一致")
        source = self._source(chapter)
        upload_id = source.get("uploadId")
        if upload_id:
            upload = self.chapters.store.load_job(str(upload_id))
            if not upload or upload.get("status") not in {"complete", "completed", "ready"}:
                raise ValueError("教材来源尚未完成识别")
            # Keep the immutable chapter revision as the source of truth while still
            # detecting an upload whose original file was replaced on disk.
            if source.get("sourceFileSha256") and verify_source_file:
                from application.services.chapter_source_preview import (
                    file_hash,
                    source_file,
                )

                path = source_file(self.chapters.store, upload)
                if path is None or file_hash(path) != source["sourceFileSha256"]:
                    raise ValueError("教材原文件已变化，请重新准备来源")
        return chapter, source

    @staticmethod
    def _selected_pages(
        source: dict[str, Any], page_start: int | None = None, page_end: int | None = None,
        *, allow_empty_candidates: bool = False, allowed_skip_pages: set[int] | None = None,
    ) -> list[dict[str, Any]]:
        start = int(page_start if page_start is not None else source.get("pageStart", 1))
        end = int(page_end if page_end is not None else source.get("pageEnd", start))
        if end < start or end - start + 1 > 80:
            raise ValueError("课件来源范围必须在 1 到 80 页之间")
        by_page = {int(page["page"]): page for page in source.get("pages", [])}
        missing = [number for number in range(start, end + 1) if number not in by_page]
        if missing:
            raise ValueError("课件范围包含缺失来源页：" + ", ".join(map(str, missing[:12])))
        pages = [by_page[number] for number in range(start, end + 1)]
        allowed_skips = allowed_skip_pages or set()
        readiness_pages = [
            page for page in pages
            if int(page["page"]) not in allowed_skips
            and not (allow_empty_candidates and not str(page.get("text") or "").strip())
        ]
        issues = source_readiness_issues(readiness_pages)
        if issues:
            raise ValueError("来源未就绪，不能确认或发布课件：" + issues[0]["message"])
        return pages

    @staticmethod
    def _verified_whole_book_skip_pages(record: dict[str, Any], source: dict[str, Any]) -> set[int]:
        """Return skip pages only from a disposition ledger bound to this source revision and file hash."""
        raw_audit = record.get("generationAudit")
        audit: dict[str, Any] = raw_audit if isinstance(raw_audit, dict) else {}
        if (audit.get("wholeBookSourceRevisionId") != source.get("sourceRevisionId")
                or audit.get("wholeBookSourceFileSha256") != source.get("sourceFileSha256")):
            return set()
        raw = audit.get("wholeBookPageDispositions")
        if not isinstance(raw, str):
            return set()
        try:
            dispositions = json.loads(raw)
        except (TypeError, ValueError):
            return set()
        if not isinstance(dispositions, list):
            return set()
        source_pages = {int(page["page"]) for page in source.get("pages", [])}
        return {
            int(item["page"])
            for item in dispositions
            if isinstance(item, dict)
            and item.get("disposition") == "skipped"
            and type(item.get("page")) is int
            and int(item["page"]) in source_pages
        }

    def _record_selected_pages(
        self,
        record: dict[str, Any],
        source: dict[str, Any],
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> tuple[set[int], list[dict[str, Any]]]:
        skipped_pages = self._verified_whole_book_skip_pages(record, source)
        start = page_start if page_start is not None else int(record["pageStart"])
        end = page_end if page_end is not None else int(record["pageEnd"])
        return skipped_pages, self._selected_pages(source, start, end, allowed_skip_pages=skipped_pages)

    @contextmanager
    def _locked_document_tx(self, courseware_id: str, *, lock_held: bool = False):
        initial = self.store.load_document(courseware_id)
        if not initial:
            raise LookupError("课件不存在")
        chapter_id = str(initial["chapterId"])
        with nullcontext() if lock_held else self.chapters.store.chapter_lock(chapter_id):
            with self.store.atomic() as connection:
                yield chapter_id, connection

    def _save_document_record(
        self,
        chapter_id: str,
        courseware_id: str,
        source_revision_id: str,
        payload: dict[str, Any],
        *,
        status: str,
        expected_version: int,
        connection: Any = None,
        deleted_at: float | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if connection is not None:
            kwargs["connection"] = connection
        if deleted_at is not None:
            kwargs["deleted_at"] = deleted_at
        return self.store.save_record(
            record_id=f"document:{courseware_id}", record_type="document",
            chapter_id=chapter_id, courseware_id=courseware_id,
            source_revision_id=source_revision_id, payload=payload,
            status=status, expected_version=expected_version, **kwargs,
        )

    @staticmethod
    def _whole_book_audit_fields(
        dispositions: list[dict[str, Any]], *, page_budget: int, source: dict[str, Any], generated_page_count: int,
    ) -> dict[str, Any]:
        return {
            "wholeBookPageDispositions": json.dumps(dispositions, ensure_ascii=False, separators=(",", ":")),
            "wholeBookPageBudget": page_budget,
            "wholeBookSourceRevisionId": str(source["sourceRevisionId"]),
            "wholeBookSourceFileSha256": str(source.get("sourceFileSha256") or ""),
            "wholeBookGeneratedPageCount": generated_page_count,
        }

    @staticmethod
    def _reject_references_to_skipped_pages(value: Any, skipped_pages: set[int]) -> None:
        """Keep later edits from reintroducing a page already classified as non-instructional."""
        if not skipped_pages:
            return
        referenced: set[int] = set()

        def collect(item: Any) -> None:
            if isinstance(item, dict):
                refs = item.get("sourceRefs")
                if isinstance(refs, list):
                    referenced.update(
                        int(ref["page"]) for ref in refs
                        if isinstance(ref, dict) and type(ref.get("page")) is int
                    )
                for child in item.values():
                    collect(child)
            elif isinstance(item, list):
                for child in item:
                    collect(child)

        collect(value)
        if referenced & skipped_pages:
            raise ValueError("课件引用不能包含已经记录为非教学内容的教材页")

    @staticmethod
    def _source_assets(source: dict[str, Any], selected_pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from application.services.courseware_assets import source_assets

        return source_assets(source, selected_pages)

    @staticmethod
    def _assets_for_page(assets: list[dict[str, Any]], source_page_numbers: set[int]) -> list[dict[str, Any]]:
        """Expose only source assets whose frozen physical page is cited by this page."""
        return [
            copy.deepcopy(asset) for asset in assets
            if asset.get("status") == "available"
            and any(
                int(ref.get("page", 0)) in source_page_numbers
                for ref in asset.get("sourceRefs", [])
                if isinstance(ref, dict)
            )
        ]

    @staticmethod
    def _source_view(source: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "sourceRevisionId": source["sourceRevisionId"],
            "pages": [{
                "page": item["page"],
                "text": item["text"],
                "sentenceIds": [sentence["sentenceId"] for sentence in item.get("sentences", [])],
                "sentences": item.get("sentences", []),
                "regions": [{
                    "regionId": region.get("regionId"),
                    "assetId": region.get("assetId"),
                    "alt": region.get("alt"),
                } for region in item.get("regions", [])],
            } for item in pages],
        }

    @classmethod
    def _validate_ref(cls, value: CoursewareSourceRef | dict[str, Any], source: dict[str, Any], pages: list[dict[str, Any]]) -> None:
        ref = value if isinstance(value, CoursewareSourceRef) else CoursewareSourceRef.model_validate(value)
        if ref.sourceRevisionId != source.get("sourceRevisionId"):
            raise ValueError("来源引用必须指向当前冻结的 sourceRevisionId")
        page = next((item for item in pages if int(item["page"]) == ref.page), None)
        if page is None:
            raise ValueError(f"来源引用第 {ref.page} 页不在当前课件范围")
        sentence_ids = {str(item.get("sentenceId")) for item in page.get("sentences", [])}
        region_ids = {str(item.get("regionId")) for item in page.get("regions", []) if item.get("regionId")}
        if any(item not in sentence_ids for item in ref.sentenceIds):
            raise ValueError("来源引用包含不存在的 sentenceId")
        if any(item not in region_ids for item in ref.regionIds):
            raise ValueError("来源引用包含不存在的 regionId")
        if ref.assetId:
            source_page_asset = (
                source.get("uploadId") and source.get("sourceFileSha256")
                and ref.assetId == f"source-page-{str(source.get('sourceRevisionId'))[:12]}-{ref.page}"
            )
            generated_ids = {item["assetId"] for item in cls._source_assets(source, [page])}
            page_asset_ids = {str(region.get("assetId")) for region in page.get("regions", []) if region.get("assetId")}
            if not source_page_asset and ref.assetId not in page_asset_ids | generated_ids:
                raise ValueError("来源引用包含当前冻结来源中不存在的 assetId")

    @classmethod
    def _validate_refs(cls, value: Any, source: dict[str, Any], pages: list[dict[str, Any]]) -> None:
        if isinstance(value, CoursewareSourceRef):
            cls._validate_ref(value, source, pages)
        elif isinstance(value, dict):
            if "sourceRevisionId" in value and "page" in value:
                cls._validate_ref(value, source, pages)
            else:
                for child in value.values():
                    cls._validate_refs(child, source, pages)
        elif isinstance(value, (list, tuple)):
            for child in value:
                cls._validate_refs(child, source, pages)
        elif hasattr(value, "model_dump"):
            cls._validate_refs(value.model_dump(), source, pages)

    def _validate_plan_output_refs(
        self,
        objectives: list[Any],
        sessions: list[Any],
        coverage_map: dict[str, Any],
        source: dict[str, Any],
        pages: list[dict[str, Any]],
        *,
        missing_objective_error: str,
    ) -> None:
        objective_ids = {item.objectiveId for item in objectives}
        for objective in objectives:
            self._validate_refs(objective.sourceRefs, source, pages)
        for session in sessions:
            for section in session.sections:
                for page in section.pages:
                    if not set(page.objectiveIds).issubset(objective_ids):
                        raise ValueError(missing_objective_error)
                    self._validate_refs(page.sourceRefs, source, pages)
        for refs in coverage_map.values():
            self._validate_refs(refs, source, pages)

    def _prompt(self, prompt_id: str) -> PromptTemplate:
        templates = self.prompt_store.active_templates() if self.prompt_store else CATALOG
        try:
            return templates[prompt_id]
        except KeyError as error:
            raise ValueError(f"课件提示词未登记：{prompt_id}") from error

    @staticmethod
    def _frozen_template(template: PromptTemplate) -> dict[str, Any]:
        return {"id": template.id, "version": template.version, "text": template.text,
                "variables": list(template.variables), "identity": template.identity()}

    @staticmethod
    def _template_from_payload(value: dict[str, Any]) -> PromptTemplate:
        return PromptTemplate(str(value["id"]), str(value["version"]), str(value["text"]), tuple(value["variables"]))

    @staticmethod
    def _runtime_audit(run: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
        """Persist actual call identity and usage without prompts or credentials."""
        usage_value = run.get("usage")
        usage: dict[str, Any] = usage_value if isinstance(usage_value, dict) else {}
        fallback_value = run.get("schemaFallback")
        schema_fallback: dict[str, Any] = fallback_value if isinstance(fallback_value, dict) else {}
        identity_value = template.get("identity")
        identity: dict[str, Any] = identity_value if isinstance(identity_value, dict) else {}
        return {
            "provider": run.get("actualProvider") or run.get("provider"),
            "model": run.get("actualModel") or run.get("model"),
            "requestedProvider": run.get("requestedProvider"),
            "requestedModel": run.get("requestedModel"),
            "fallback": bool(run.get("fallback", False)),
            "durationMs": run.get("durationMs"),
            "promptChars": run.get("promptChars"),
            "maxOutputTokens": run.get("maxOutputTokens"),
            "promptTokens": usage.get("promptTokens"),
            "outputTokens": usage.get("outputTokens"),
            "providerAttempts": run.get("providerAttempts"),
            "schemaFallback": bool(schema_fallback.get("used", False)),
            "promptId": template.get("id"),
            "promptVersion": template.get("version"),
            "promptHash": identity.get("contentHash"),
        }

    @staticmethod
    def _job_summary(job: dict[str, Any] | None) -> dict[str, Any] | None:
        if not job:
            return None
        return {key: job.get(key) for key in ("jobId", "jobType", "status", "attemptCount", "progress", "message", "result")}

    def _document(
        self, courseware_id: str, *, lock: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        doc = self.store.load_document(courseware_id, lock=lock)
        if not doc or doc.get("status") == "deleted" or doc.get("deletedAt"):
            raise LookupError("课件不存在")
        chapter, source = self._chapter(str(doc["chapterId"]), lock=lock)
        if doc.get("sourceRevisionId") != source.get("sourceRevisionId"):
            raise ValueError("教材来源已变化，旧课件不能继续编辑")
        plan = self.store.load_plan(str(doc["chapterId"]), lock=lock)
        if not owns_document(plan, doc):
            raise LookupError("课件规划已更新，此草稿已被新版本取代")
        return chapter, source, doc

    @staticmethod
    def _with_asset_urls(document: dict[str, Any], *, publication_id: str | None = None) -> dict[str, Any]:
        result = copy.deepcopy(document)
        courseware_id = result["coursewareId"]
        suffix = f"?publicationId={publication_id}" if publication_id else ""
        for asset in result.get("assets", []):
            asset["src"] = (
                f"/api/courseware/{courseware_id}/assets/{asset['assetId']}{suffix}"
                if asset.get("status") == "available" else None
            )
        return result
