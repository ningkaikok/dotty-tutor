"""Whole-book page disposition validation and blank-page raster verification."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from application.job_worker import JobExecutionContext, TerminalJobError
from application.services.courseware_base import CoursewareServiceBase
from domain.contracts.courseware import CoursewarePlan
from domain.contracts.whole_book import WholeBookPlanDraftOutput


class CoursewareWholeBookPlanMixin(CoursewareServiceBase):
    """Validate and persist whole-book non-instructional page skip decisions."""

    @staticmethod
    def _whole_book_dispositions(plan: dict[str, Any]) -> list[dict[str, Any]]:
        raw = (plan.get("generationAudit") or {}).get("wholeBookPageDispositions")
        if not isinstance(raw, str):
            return []
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return []
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    def _whole_book_skip_is_supported(
        self, reason: str, page: dict[str, Any], source: dict[str, Any], chapter_id: str,
    ) -> bool:
        text = str(page.get("text") or "").strip()
        first_lines = "\n".join(text.splitlines()[:5]).lower()
        if page.get("flags"):
            return False
        if reason == "blank_page":
            return not text and self._source_page_is_visually_blank(chapter_id, source, int(page["page"]))
        if reason == "table_of_contents":
            return bool(re.search(r"^(目录|table\s+of\s+contents|contents)\b", first_lines, re.I))
        if reason == "copyright_or_legal":
            return len(text) <= 600 and bool(re.search(
                r"copyright|all rights reserved|版权所有|版权声明|出版信息", first_lines, re.I,
            ))
        if reason == "index_or_glossary":
            return bool(re.search(r"^(index|glossary|索引|词汇表|术语表)\b", first_lines, re.I))
        if reason == "cover_or_title":
            return int(page.get("page", 999)) <= 3 and len(text) <= 220 and not re.search(
                r"[.!?。！？]{2,}", text,
            ) and bool(re.search(
                r"textbook|student.?s? book|coursebook|isbn|publisher|出版社|教科书|教材|年级|学年|封面|课程标准",
                first_lines, re.I,
            ))
        return False

    def _source_page_is_visually_blank(self, chapter_id: str, source: dict[str, Any], page_number: int) -> bool:
        """Treat OCR-empty pages as blank only when neither PDF text nor raster ink remains."""
        try:
            from PIL import Image
            from pypdf import PdfReader

            from application.services.chapter_source_preview import (
                ChapterSourcePreview,
                file_hash,
                source_file,
            )

            upload_id = source.get("uploadId")
            upload = self.chapters.store.load_job(str(upload_id)) if upload_id else None
            original_pdf = source_file(self.chapters.store, upload) if upload else None
            if (original_pdf is None or not source.get("sourceFileSha256")
                    or file_hash(original_pdf) != source["sourceFileSha256"]):
                return False
            pdf_pages = PdfReader(original_pdf).pages
            if page_number < 1 or page_number > len(pdf_pages) or (pdf_pages[page_number - 1].extract_text() or "").strip():
                return False

            preview = ChapterSourcePreview(self.chapters.store).get(
                chapter_id, str(source["sourceRevisionId"]), page_number,
            )
            with Image.open(preview) as raster:
                gray = raster.convert("L")
                if sum(gray.histogram()[:246]) < 8:
                    return True
                ink = gray.point([255 if value < 246 else 0 for value in range(256)]).tobytes()
                width, height = gray.size
            # At render resolution, a connected cluster of a few antialiased
            # strokes is content. Isolated scan specks may still be ignored.
            visited = bytearray(len(ink))
            for offset, value in enumerate(ink):
                if not value or visited[offset]:
                    continue
                visited[offset] = 1
                stack = [offset]
                cluster_size = 0
                while stack:
                    current = stack.pop()
                    cluster_size += 1
                    if cluster_size >= 8:
                        return False
                    x, y = current % width, current // width
                    for neighbor_y in range(max(0, y - 1), min(height, y + 2)):
                        row = neighbor_y * width
                        for neighbor_x in range(max(0, x - 1), min(width, x + 2)):
                            neighbor = row + neighbor_x
                            if ink[neighbor] and not visited[neighbor]:
                                visited[neighbor] = 1
                                stack.append(neighbor)
            return True
        except Exception:
            # Missing renderer or an untrusted/stale preview means this page needs
            # a human check; an OCR-empty image alone is never proof of blankness.
            return False

    def _validate_whole_book_plan(
        self,
        output: WholeBookPlanDraftOutput,
        source: dict[str, Any],
        pages: list[dict[str, Any]],
        *,
        page_budget: int,
        chapter_id: str,
    ) -> list[dict[str, Any]]:
        expected = {int(page["page"]) for page in pages}
        dispositions = [item.model_dump(mode="json") for item in output.pageDispositions]
        by_page = {int(item["page"]): item for item in dispositions}
        if len(by_page) != len(dispositions) or set(by_page) != expected:
            raise ValueError("整本规划必须为本批每个原PDF页码提供且只提供一条处理记录")
        outlines = [page for session in output.sessions for section in session.sections for page in section.pages]
        if len(outlines) > page_budget:
            raise ValueError(f"本批规划超过 {page_budget} 个课件页面的制作预算，请缩小或复核原页范围")
        covered = {number for number, item in by_page.items() if item["disposition"] == "covered"}
        referenced = {int(ref.page) for outline in outlines for ref in outline.sourceRefs}
        all_cited = referenced | {
            int(ref.page) for objective in output.objectives for ref in objective.sourceRefs
        } | {
            int(ref.page) for refs in output.coverageMap.values() for ref in refs
        }
        if referenced != covered or not all_cited.issubset(covered):
            raise ValueError("整本规划必须覆盖每个有效教学页；已跳过的非教学页不能进入课时引用")
        pages_by_number = {int(page["page"]): page for page in pages}
        for page_number, item in by_page.items():
            if item["disposition"] == "skipped" and not self._whole_book_skip_is_supported(
                str(item.get("reason") or ""), pages_by_number[page_number], source, chapter_id,
            ):
                raise ValueError(f"第 {page_number} 页不符合声明的跳过原因，请保留教学内容或人工核对原页")
        self._validate_plan_output_refs(
            output.objectives, output.sessions, output.coverageMap, source, pages,
            missing_objective_error="整本规划页面引用了不存在的教学目标",
        )
        return dispositions

    def _save_whole_book_skipped_plan(
        self,
        payload: dict[str, Any],
        source: dict[str, Any],
        context: JobExecutionContext,
        runtime_result: dict[str, Any],
        dispositions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        current_plan = self.store.load_plan(str(payload["chapterId"]))
        if current_plan is None:
            raise TerminalJobError("整本规划草稿不存在")
        if any(item.get("disposition") != "skipped" for item in dispositions):
            raise ValueError("本批包含教学页，不能将整批记录为非教学页")
        audit = self._runtime_audit(runtime_result, payload["frozenTemplate"])
        audit.update(self._whole_book_audit_fields(
            dispositions,
            page_budget=int((payload.get("wholeBook") or {}).get("pageBudget", 45)),
            source=source, generated_page_count=0,
        ))
        plan = CoursewarePlan.model_validate({
            **current_plan,
            "objectives": [], "sessions": [], "coverageMap": {},
            "status": "draft", "generationStatus": "completed",
            "generationAudit": audit, "updatedAt": time.time(),
        }).model_dump()
        saved = self.store.checkpoint_plan(
            context=context,
            chapter_id=str(payload["chapterId"]),
            chapter_version=int(payload["chapterVersion"]),
            source_revision_id=str(source["sourceRevisionId"]),
            expected_plan_record_version=int(payload["expectedPlanRecordVersion"]),
            plan=plan,
            now=time.time(),
        )
        return {
            "chapterId": payload["chapterId"], "planVersion": saved["planVersion"],
            "status": "completed_non_instructional",
        }
