"""Courseware page authoring, regeneration, and controlled source asset delivery."""

from __future__ import annotations

import copy
import hashlib
import json
import time
import uuid
from typing import Any

from application.job_worker import JobCancelled, JobExecutionContext, TerminalJobError
from application.services.courseware_base import CoursewareServiceBase
from domain.contracts.courseware import (
    CoursewareActivityBlock,
    CoursewareDocument,
    CoursewareImageBlock,
    CoursewarePageDraftOutput,
    CoursewareSourceRef,
)
from domain.courseware.batches import objectives_for_version
from domain.courseware.model_output import generation_schema
from infrastructure.runtime.job_snapshot import (
    current_job_runtime_snapshot,
    use_job_runtime_snapshot,
)
from infrastructure.runtime.model_runtime import ModelSelection


class CoursewareGenerationMixin(CoursewareServiceBase):
    """Resolve controlled assets and execute per-page courseware generation jobs."""

    def get_chapter_assets(
        self,
        courseware_id: str,
        asset_id: str,
        *,
        publication_id: str | None = None,
        teacher_preview: bool = False,
    ) -> tuple[str, str]:
        """Resolve a controlled source asset from a draft or immutable publication."""
        if publication_id:
            publication = self.store.load_publication(publication_id)
            if (not publication or publication["coursewareId"] != courseware_id
                    or (publication["distributionScope"] not in {"classroom", "public"}
                        and not (teacher_preview and publication["distributionScope"] == "private"))):
                raise LookupError("课件素材不存在")
            target = publication["snapshot"]
            document = self.store.load_document(courseware_id)
            chapter = self.chapters.store.load_chapter(str(target.get("chapterId", "")))
            if (not document or document.get("deletedAt") or document.get("status") == "deleted"
                    or not chapter or chapter.get("deletedAt")):
                raise LookupError("课件素材不存在")
            source = next((item for item in chapter.get("sourceRevisions", [])
                           if item.get("sourceRevisionId") == target.get("sourceRevisionId")), None)
            if not source:
                raise LookupError("课件素材不存在")
        else:
            chapter, source, target = self._document(courseware_id)
        asset = next((item for item in target.get("assets", []) if item.get("assetId") == asset_id), None)
        if not asset or asset.get("status") != "available" or asset.get("kind") not in {"source_page", "source_image"}:
            raise LookupError("课件素材不存在")
        ref = next((item for item in asset.get("sourceRefs", [])
                    if item.get("assetId") == asset_id
                    and item.get("sourceRevisionId") == target.get("sourceRevisionId")
                    and int(target.get("pageStart", 0)) <= int(item.get("page", 0)) <= int(target.get("pageEnd", -1))), None)
        if not ref:
            raise ValueError("素材缺少可解析的来源定位")
        from application.services.chapter_source_preview import ChapterSourcePreview

        path = ChapterSourcePreview(self.chapters.store).get(
            chapter["chapterId"], str(ref["sourceRevisionId"]), int(ref["page"]),
        )
        if asset.get("sourceFileSha256") and asset["sourceFileSha256"] != source.get("sourceFileSha256"):
            raise ValueError("素材原文件身份与冻结来源不一致")
        if asset.get("kind") == "source_image":
            from application.services.courseware_assets import crop_source_asset

            path = crop_source_asset(path, source, int(ref["page"]), asset)
        return str(path), "image/png"

    def regenerate_page(
        self, courseware_id: str, page_id: str, *, expected_record_version: int,
        reason: str, command_id: str, _chapter_lock_held: bool = False,
    ) -> dict[str, Any]:
        idempotency_key = f"courseware-regenerate:{courseware_id}:{page_id}:{command_id}"
        request_hash = hashlib.sha256(
            f"{courseware_id}:{page_id}:{expected_record_version}:{reason.strip()}".encode(),
        ).hexdigest()
        # Automation already holds the session advisory lock; acquiring it through
        # another connection would wait for itself indefinitely.
        with self._locked_document_tx(courseware_id, lock_held=_chapter_lock_held) as (chapter_id, connection):
            chapter, source = self._chapter(chapter_id, lock=True)
            document = self.store.load_document(courseware_id, lock=True)
            if not document or document.get("status") == "deleted":
                raise LookupError("课件不存在")
            existing_job = self.jobs.get_by_idempotency_key(idempotency_key, connection=connection, lock=True)
            if existing_job:
                if (existing_job.get("payload") or {}).get("requestHash") != request_hash:
                    raise ValueError("重做命令已用于其他页面内容或版本")
                if document.get("generationJobId") != existing_job["jobId"]:
                    raise ValueError("该重做命令已被更新课件版本取代")
                return {"document": self._with_asset_urls(document), "job": self._job_summary(existing_job)}
            if int(document["recordVersion"]) != expected_record_version:
                raise ValueError("课件已更新，请刷新后重做页面")
            if document.get("sourceRevisionId") != source["sourceRevisionId"]:
                raise ValueError("教材来源已变化，旧课件不能继续编辑")
            if document.get("generationStatus") in {"queued", "running"}:
                raise ValueError("课件仍有生成任务正在运行")
            page = next((item for item in document["pages"] if item["pageId"] == page_id), None)
            if not page:
                raise LookupError("课件页面不存在")
            profile = self.profiles.get(str(document["subject"]))
            template = self._prompt(profile.page_prompt_id)
            _, selected = self._record_selected_pages(document, source)
            page_source_numbers = {int(ref["page"]) for ref in page.get("sourceRefs", [])}
            page_source = [item for item in selected if int(item["page"]) in page_source_numbers]
            if not page_source:
                raise ValueError("页面来源引用不在课件选定页段内")
            old_job_id = document.get("generationJobId")
            job_id = uuid.uuid4().hex
            page.update({"generationStatus": "queued", "reviewStatus": "pending", "error": None, "version": int(page["version"]) + 1})
            document.update({"generationStatus": "queued", "reviewStatus": "pending", "status": "draft",
                             "generationJobId": job_id, "updatedAt": time.time()})
            saved = self._save_document_record(
                chapter["chapterId"], courseware_id, source["sourceRevisionId"], document,
                status="draft", expected_version=expected_record_version, connection=connection,
            )
            if old_job_id:
                self.jobs.request_cancel(str(old_job_id), connection=connection)
            plan = self.store.load_plan(chapter_id, lock=True)
            payload = {
                "chapterId": chapter_id, "chapterVersion": int(chapter["recordVersion"]),
                "sourceRevisionId": source["sourceRevisionId"], "planVersion": int(document["planVersion"]),
                "coursewareId": courseware_id, "documentVersion": int(saved["recordVersion"]),
                "pageIds": [page_id], "pageVersions": {page_id: int(page["version"])},
                "sourcePages": self._source_view(source, page_source)["pages"],
                "sourceAssets": {page_id: self._assets_for_page(document.get("assets", []), page_source_numbers)},
                "objectives": objectives_for_version(plan, int(document["planVersion"])),
                "audience": document.get("audience", ""), "languagePolicy": document.get("languagePolicy", ""),
                "frozenTemplate": self._frozen_template(template),
                "runtimeSnapshot": current_job_runtime_snapshot(), "regenerationReason": reason.strip(),
                "requestHash": request_hash,
            }
            job = self.jobs.create_job(
                "courseware.document.generate", payload, job_id=job_id,
                idempotency_key=idempotency_key, max_attempts=2,
                connection=connection, reject_payload_mismatch=True,
            )
            return {"document": saved, "job": self._job_summary(job)}

    def run_document_generation(
        self, payload: dict[str, Any], cancellation_check: Any, context: JobExecutionContext,
    ) -> dict[str, Any]:
        chapter, source, document = self._document(str(payload["coursewareId"]))
        if int(chapter["recordVersion"]) != int(payload["chapterVersion"]):
            raise TerminalJobError("教材章节已变化，旧页面生成未写入")
        if document.get("generationJobId") != context.job_id:
            raise TerminalJobError("页面生成任务已被新编辑或新任务取代")
        if int(document["planVersion"]) != int(payload["planVersion"]):
            raise TerminalJobError("课件规划已变化，旧页面生成未写入")
        _, selected = self._record_selected_pages(document, source)
        source_pages_by_number = {int(item["page"]): item for item in payload["sourcePages"]}
        template = self._template_from_payload(payload["frozenTemplate"])
        selection = payload["runtimeSnapshot"]["generation"]
        expected_doc_version = int(document["recordVersion"])
        page_ids = list(payload["pageIds"])
        page_versions = {str(key): int(value) for key, value in (payload.get("pageVersions") or {}).items()}
        active_page_id: str | None = None
        try:
            with use_job_runtime_snapshot(payload):
                for index, page_id in enumerate(page_ids):
                    active_page_id = str(page_id)
                    if cancellation_check():
                        raise JobCancelled()
                    current_doc = self.store.load_document(str(payload["coursewareId"]))
                    if not current_doc or current_doc.get("generationJobId") != context.job_id:
                        raise TerminalJobError("课件已被新编辑或新任务取代")
                    outline = next((item for item in current_doc["pages"] if item["pageId"] == page_id), None)
                    if not outline:
                        raise TerminalJobError("目标页面不存在")
                    pinned_page_version = page_versions.get(str(page_id), int(outline["version"]))
                    if (outline.get("generationStatus") == "completed"
                            and int(outline["version"]) == pinned_page_version + 1):
                        # Reuse an already committed checkpoint after a lease loss.
                        expected_doc_version = int(current_doc["recordVersion"])
                        continue
                    if int(outline["version"]) != pinned_page_version:
                        raise TerminalJobError("目标页面版本已被教师编辑或其他任务更新")
                    refs = [CoursewareSourceRef.model_validate(item) for item in outline.get("sourceRefs", [])]
                    page_numbers = {ref.page for ref in refs}
                    page_source = [source_pages_by_number[number] for number in sorted(page_numbers) if number in source_pages_by_number]
                    if not page_source:
                        raise ValueError("页面大纲没有可用于生成的来源页")
                    page_assets = list((payload.get("sourceAssets") or {}).get(str(page_id), []))
                    allowed_asset_ids = {
                        str(item.get("assetId")) for item in page_assets
                        if item.get("status") == "available" and item.get("assetId")
                    }
                    section = next((item for item in current_doc["sections"] if outline["pageId"] in item["pageIds"]), None)
                    objectives = [item for item in payload.get("objectives", []) if item.get("objectiveId") in outline.get("objectiveIds", [])]
                    prompt = template.render(
                        chapter=json.dumps({"title": chapter["title"], "subject": chapter["subject"]}, ensure_ascii=False),
                        section=json.dumps(section or {}, ensure_ascii=False),
                        page_outline=json.dumps({key: outline.get(key) for key in (
                            "pageId", "title", "pageKind", "layout", "objectiveIds", "sourceRefs", "estimatedMinutes",
                        )}, ensure_ascii=False),
                        objectives=json.dumps(objectives, ensure_ascii=False),
                        audience=str(payload.get("audience", document.get("audience", ""))),
                        language_policy=str(payload.get("languagePolicy", document.get("languagePolicy", ""))),
                        source=json.dumps({
                            "sourceRevisionId": source["sourceRevisionId"], "pages": page_source, "assets": page_assets,
                        }, ensure_ascii=False),
                    )
                    if payload.get("regenerationReason"):
                        prompt += "\nRepair instructions from the previous check (retain the outline and valid source references):\n" + str(payload["regenerationReason"])
                    draft, run = self.runtime.generate_json(
                        prompt, generation_schema(CoursewarePageDraftOutput, source=source, pages=page_source,
                            asset_ids=sorted(allowed_asset_ids)), max_tokens=3600,
                        task="courseware_page_generation",
                        selection=ModelSelection(selection["provider"], selection["model"]),
                    )
                    content = CoursewarePageDraftOutput.model_validate(draft)
                    self._validate_refs(content, source, page_source)
                    for block in content.blocks:
                        if isinstance(block, CoursewareImageBlock) and block.assetId not in allowed_asset_ids:
                            raise ValueError("生成页面引用了未提供或未登记的受控教材素材")
                    if not content.blocks:
                        raise ValueError(f"页面 {page_id} 生成内容为空")
                    if any(not set(item.objectiveIds).issubset(set(outline.get("objectiveIds", [])))
                           for item in content.blocks if isinstance(item, CoursewareActivityBlock)):
                        raise ValueError("页面互动活动引用了未声明的教学目标")
                    page_value = {
                        **outline,
                        "blocks": [item.model_dump() for item in content.blocks],
                        "teacherNotes": content.teacherNotes,
                        "revealSteps": [{**item.model_dump(), "reviewStatus": "pending"} for item in content.revealSteps],
                        "attributionText": source.get("attributionText"),
                        "generationAudit": self._runtime_audit(run, payload["frozenTemplate"]),
                        "generationStatus": "completed", "reviewStatus": "pending",
                        "version": int(outline["version"]), "error": None,
                    }
                    candidate = copy.deepcopy(current_doc)
                    replace_index = next(i for i, item in enumerate(candidate["pages"]) if item["pageId"] == page_id)
                    candidate["pages"][replace_index] = {**page_value, "version": int(outline["version"]) + 1}
                    candidate["generationStatus"] = "running"
                    self._validate_refs(candidate, source, selected)
                    CoursewareDocument.model_validate(candidate)
                    saved = self.store.save_generated_page(
                        context=context,
                        chapter_id=str(payload["chapterId"]), chapter_version=int(payload["chapterVersion"]),
                        source_revision_id=str(payload["sourceRevisionId"]), plan_version=int(payload["planVersion"]),
                        courseware_id=str(payload["coursewareId"]), expected_document_version=expected_doc_version,
                        page_id=page_id, page_version=pinned_page_version, generated_page=page_value,
                        progress=20 + int(70 * (index + 1) / max(len(page_ids), 1)), now=time.time(),
                    )
                    expected_doc_version = int(saved["recordVersion"])
            # The next job and completed pages commit together: closing the browser
            # or losing this Worker's response cannot strand an automatic lesson.
            with self.store.atomic():
                final = self.store.finish_generation(
                    context=context,
                    chapter_id=str(payload["chapterId"]), chapter_version=int(payload["chapterVersion"]),
                    source_revision_id=str(payload["sourceRevisionId"]), plan_version=int(payload["planVersion"]),
                    courseware_id=str(payload["coursewareId"]), expected_document_version=expected_doc_version,
                    now=time.time(),
                )
                if self.automation is not None:
                    with use_job_runtime_snapshot(payload):
                        final = self.automation.enqueue(final)
            return {"coursewareId": payload["coursewareId"], "generationStatus": "completed", "recordVersion": final["recordVersion"]}
        except JobCancelled:
            raise
        except Exception as error:
            self.store.mark_generation_failed(
                context=context,
                chapter_id=str(payload["chapterId"]), chapter_version=int(payload["chapterVersion"]),
                source_revision_id=str(payload["sourceRevisionId"]), plan_version=int(payload["planVersion"]),
                courseware_id=str(payload["coursewareId"]), expected_document_version=expected_doc_version,
                error=str(error), failed_page_id=active_page_id, now=time.time(),
            )
            raise
