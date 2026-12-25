"""Courseware draft editing, review, immutable publication, student projection, and attempts."""

from __future__ import annotations

import copy
import time
import uuid
from typing import Any

from application.services.courseware_generation import CoursewareGenerationMixin
from domain.contracts.courseware import (
    CoursewareActivityBlock,
    CoursewareAttemptRequest,
    CoursewareDocument,
    CoursewareImageBlock,
    CoursewarePageContent,
    CoursewarePublicActivityBlock,
    CoursewarePublicDocument,
    CoursewarePublicPage,
)
from domain.courseware.assessment import assess_activity
from domain.courseware.batches import (
    active_plan_versions,
    objectives_for_version,
    owns_document,
)
from domain.courseware.quality import document_page_issues


class CoursewarePublishingMixin(CoursewareGenerationMixin):
    """Handle draft edits, teacher review, immutable publication, playback, and attempts."""

    def list_chapter_documents(self, chapter_id: str) -> dict[str, Any]:
        self._chapter(chapter_id)
        items = []
        plan = self.store.load_plan(chapter_id)
        for document in self.store.list_documents(chapter_id):
            document = self.store.with_automation_status(document)
            if document.get("status") == "deleted":
                continue
            # Retained batches stay listed; only drafts of replaced plans drop out.
            if plan and int(document.get("planVersion", 0)) not in active_plan_versions(
                plan, str(plan.get("sourceRevisionId")),
            ):
                continue
            items.append({key: document.get(key) for key in (
                "coursewareId", "title", "status", "generationStatus", "recordVersion",
                "publicationId", "automation",
            )} | {"pageCount": len(document.get("pages", []))})
        return {"items": items}

    def get_document(self, courseware_id: str) -> dict[str, Any]:
        _, source, document = self._document(courseware_id)
        _, selected = self._record_selected_pages(document, source)
        self._validate_refs(document, source, selected)
        result = CoursewareDocument.model_validate(self.store.with_automation_status(document)).model_dump()
        return self._with_asset_urls(result)

    def edit_page(
        self, courseware_id: str, page_id: str, *, content: CoursewarePageContent,
        expected_record_version: int,
    ) -> dict[str, Any]:
        with self._locked_document_tx(courseware_id):
            return self._edit_page_locked(
                courseware_id, page_id, content=content, expected_record_version=expected_record_version,
            )

    def _edit_page_locked(
        self, courseware_id: str, page_id: str, *, content: CoursewarePageContent,
        expected_record_version: int,
    ) -> dict[str, Any]:
        chapter, source, document = self._document(courseware_id, lock=True)
        if int(document["recordVersion"]) != expected_record_version:
            raise ValueError("课件已更新，请刷新后重新编辑")
        if document.get("generationStatus") in {"queued", "running"}:
            raise ValueError("页面生成中，暂时不能编辑")
        page = next((item for item in document["pages"] if item["pageId"] == page_id), None)
        if not page:
            raise LookupError("课件页面不存在")
        skipped_pages, selected = self._record_selected_pages(document, source)
        self._validate_refs(content, source, selected)
        self._reject_references_to_skipped_pages(content.model_dump(), skipped_pages)
        plan = self.store.load_plan(chapter["chapterId"], lock=True)
        objectives = {item["objectiveId"] for item in objectives_for_version(plan, int(document["planVersion"]))}
        if not set(content.objectiveIds).issubset(objectives):
            raise ValueError("页面只能引用已声明的教学目标")
        asset_ids = {item["assetId"] for item in document.get("assets", []) if item.get("status") == "available"}
        for block in content.blocks:
            if isinstance(block, CoursewareActivityBlock) and not set(block.objectiveIds).issubset(objectives):
                raise ValueError("活动只能引用已声明的教学目标")
            if isinstance(block, CoursewareImageBlock) and block.assetId not in asset_ids:
                raise ValueError("图片块必须引用课件中已登记且可用的素材")
        page.update(content.model_dump())
        if document.get("automation"):
            document["automation"].update(status="paused", message="已保留手动修改，可预览后自行保存教程。")
        page.update({"version": int(page["version"]) + 1, "reviewStatus": "pending", "generationStatus": "completed", "error": None})
        section = next(item for item in document["sections"] if page_id in item["pageIds"])
        section["estimatedMinutes"] = sum(
            int(item["estimatedMinutes"]) for item in document["pages"] if item["pageId"] in section["pageIds"]
        )
        document["durationMinutes"] = sum(int(item["estimatedMinutes"]) for item in document["sections"])
        if document["durationMinutes"] < 10 or document["durationMinutes"] > 120:
            raise ValueError("课件总时长必须在 10 到 120 分钟之间")
        document.update({
            "status": "draft", "reviewStatus": "pending",
            "reviewIssues": [item for item in document.get("reviewIssues", []) if item.get("pageId") != page_id],
            "updatedAt": time.time(),
        })
        self._validate_refs(document, source, selected)
        validated = CoursewareDocument.model_validate(document).model_dump()
        saved = self._save_document_record(
            chapter["chapterId"], courseware_id, source["sourceRevisionId"], validated,
            status="draft", expected_version=expected_record_version,
        )
        return self._with_asset_urls(saved)

    def review_document(
        self, courseware_id: str, *, decision: str, page_ids: list[str],
        note: str, expected_record_version: int, actor_id: str,
    ) -> dict[str, Any]:
        with self._locked_document_tx(courseware_id):
            return self._review_document_locked(
                courseware_id, decision=decision, page_ids=page_ids,
                note=note, expected_record_version=expected_record_version, actor_id=actor_id,
            )

    def _review_document_locked(
        self, courseware_id: str, *, decision: str, page_ids: list[str],
        note: str, expected_record_version: int, actor_id: str,
    ) -> dict[str, Any]:
        chapter, source, document = self._document(courseware_id, lock=True)
        if int(document["recordVersion"]) != expected_record_version:
            raise ValueError("课件已更新，请刷新后重新审核")
        if document.get("automation"):
            document["automation"].update(status="paused", message="已切换为手动处理。")
        _, selected = self._record_selected_pages(document, source)
        pages = document.get("pages", [])
        targets = page_ids or [item["pageId"] for item in pages]
        if len(targets) != len(set(targets)):
            raise ValueError("审核页面不能重复")
        if set(targets) - {item["pageId"] for item in pages}:
            raise LookupError("审核目标页面不存在")
        target_pages = [item for item in pages if item["pageId"] in targets]
        if any(item["generationStatus"] != "completed" for item in target_pages):
            raise ValueError("页面生成完成后才能审核")
        self._validate_refs(target_pages, source, selected)
        if decision == "approve":
            issues = document_page_issues(
                self._with_asset_urls({**document, "pages": target_pages}), selected,
            )
            if issues:
                raise ValueError("页面未通过结构与来源质量检查：" + "; ".join(str(item["message"]) for item in issues[:8]))
        for page in target_pages:
            page["reviewStatus"] = "approved" if decision == "approve" else "changes_requested"
        now = time.time()
        records = list(document.get("reviewRecords", []))
        records.append({"actorId": actor_id, "decision": decision, "note": note[:2000], "pageIds": targets, "createdAt": now})
        document["reviewRecords"] = records[-500:]
        ready = all(item.get("reviewStatus") == "approved" for item in pages)
        document["reviewStatus"] = "ready" if ready else ("changes_requested" if decision == "request_changes" else "in_review")
        document["status"] = "ready" if ready else "in_review"
        document["updatedAt"] = now
        validated = CoursewareDocument.model_validate(document).model_dump()
        saved = self._save_document_record(
            chapter["chapterId"], courseware_id, source["sourceRevisionId"], validated,
            status=document["status"], expected_version=expected_record_version,
        )
        return self._with_asset_urls(saved)

    def publish(
        self, courseware_id: str, *, expected_record_version: int,
        confirm_review: bool = False, actor_id: str = "",
    ) -> dict[str, Any]:
        with self._locked_document_tx(courseware_id) as (chapter_id, connection):
            chapter, source, document = self._document(courseware_id, lock=True)
            plan = self.store.load_plan(chapter_id, lock=True)
            if not owns_document(plan, document) or document.get("sourceRevisionId") != source["sourceRevisionId"]:
                raise ValueError("教材来源或课件规划已变化，不能发布旧草稿")
            if int(document["recordVersion"]) != expected_record_version:
                raise ValueError("课件已更新，请刷新后重新发布")
            if confirm_review:
                if not actor_id:
                    raise ValueError("最终预览确认需要当前教师身份")
                document = self._review_document_locked(
                    courseware_id, decision="approve", page_ids=[],
                    note="最终预览确认并发布", expected_record_version=expected_record_version, actor_id=actor_id,
                )
                expected_record_version = int(document["recordVersion"])
            return self._publish_locked(
                connection, chapter, source, document, expected_record_version=expected_record_version,
            )

    def _publish_locked(
        self, connection: Any, chapter: dict[str, Any], source: dict[str, Any],
        document: dict[str, Any], *, expected_record_version: int,
    ) -> dict[str, Any]:
        courseware_id = str(document["coursewareId"])
        if int(document["recordVersion"]) != expected_record_version:
            raise ValueError("课件已更新，请刷新后重新发布")
        if document.get("status") != "ready" or document.get("reviewStatus") != "ready":
            raise ValueError("课件所有页面必须通过教师审核后才能发布")
        if document.get("generationStatus") != "completed" or any(item.get("generationStatus") != "completed" for item in document.get("pages", [])):
            raise ValueError("课件所有页面必须完成生成后才能发布")
        if document.get("reviewIssues"):
            raise ValueError("课件仍有未解决的质量问题，不能发布")
        scope = str(source.get("distributionScope") or "private")
        if scope != "private" and (not source.get("license") or not source.get("attributionText")):
            raise ValueError("发布前必须登记教材许可与署名文本")
        _, selected = self._record_selected_pages(document, source)
        issues = document_page_issues(self._with_asset_urls(document), selected)
        if issues:
            raise ValueError("课件未通过结构与来源质量检查：" + "; ".join(str(item["message"]) for item in issues[:8]))
        self._validate_refs(document, source, selected)
        order = {"private": 0, "classroom": 1, "public": 2}
        for asset in document.get("assets", []):
            if asset.get("status") != "available" or not asset.get("sourceRefs"):
                raise ValueError("所有发布素材必须有可用状态和可解析来源")
            self._validate_refs(asset["sourceRefs"], source, selected)
            if order.get(str(asset.get("distributionScope")), -1) < order[scope]:
                raise ValueError("课件素材许可范围小于本次发布范围")
            if scope != "private" and asset.get("origin") == "textbook" and (not asset.get("license") or not asset.get("attributionText")):
                raise ValueError("发布中的教材素材必须登记许可和署名")
            if asset.get("kind") not in {"source_page", "source_image"}:
                raise ValueError("仅发布由受控来源预览服务解析的原页或冻结区域素材")
            self.get_chapter_assets(courseware_id, str(asset["assetId"]))
        snapshot = CoursewareDocument.model_validate({**document, "status": "published", "publicationId": None}).model_dump()
        publication_id = uuid.uuid4().hex
        latest = self.store.latest_publication(courseware_id)
        version = int(latest["version"]) + 1 if latest else 1
        snapshot["publicationId"] = publication_id
        snapshot["assets"] = self._with_asset_urls(snapshot)["assets"]
        now = time.time()
        publication = {
            "publicationId": publication_id, "coursewareId": courseware_id,
            "version": version, "sourceRevisionId": source["sourceRevisionId"],
            "sourceTitle": source.get("sourceTitle") or chapter["title"],
            "sourceUrl": source.get("sourceUrl"), "attributionText": source["attributionText"],
            "distributionScope": scope, "snapshot": snapshot,
            "reviewRecords": document.get("reviewRecords", []), "publishedAt": now,
        }
        current = self.store.load_document(courseware_id, lock=True)
        if not current or current.get("recordVersion") != expected_record_version:
            raise ValueError("课件已更新，请刷新后重新发布")
        self.store.save_publication(publication, connection=connection)
        current.update({"status": "published", "publicationId": publication_id, "version": version, "updatedAt": now})
        self._save_document_record(
            chapter["chapterId"], courseware_id, source["sourceRevisionId"], current,
            status="published", expected_version=expected_record_version, connection=connection,
        )
        return publication

    def _load_visible_publication(
        self,
        courseware_id: str,
        publication_id: str | None = None,
        *,
        require_public_scope: bool = False,
        missing_error: str = "课件不存在",
    ) -> dict[str, Any]:
        publication = self.store.load_publication(publication_id) if publication_id else self.store.latest_publication(courseware_id)
        if (not publication or publication["coursewareId"] != courseware_id
                or (require_public_scope and publication["distributionScope"] not in {"classroom", "public"})):
            raise LookupError(missing_error)
        self._assert_publication_visible(courseware_id, publication)
        return publication

    def get_presentation(self, courseware_id: str, publication_id: str | None = None) -> dict[str, Any]:
        publication = self._load_visible_publication(courseware_id, publication_id, missing_error="课件发布版本不存在")
        document = CoursewareDocument.model_validate(publication["snapshot"]).model_dump()
        document = self._with_asset_urls(document, publication_id=publication["publicationId"])
        return {
            "coursewareId": courseware_id, "publicationId": publication["publicationId"],
            "version": publication["version"], "sourceTitle": publication.get("sourceTitle"),
            "sourceUrl": publication.get("sourceUrl"), "sourceLicense": document.get("sourceLicense"),
            "attributionText": publication.get("attributionText"),
            "distributionScope": publication["distributionScope"], "document": document,
        }

    def get_published(self, courseware_id: str, publication_id: str | None = None) -> dict[str, Any]:
        publication = self._load_visible_publication(courseware_id, publication_id, require_public_scope=True)
        snapshot = copy.deepcopy(publication["snapshot"])
        assets = self._with_asset_urls(snapshot, publication_id=publication["publicationId"])["assets"]
        pages = []
        for page in snapshot.get("pages", []):
            blocks = []
            for block in page.get("blocks", []):
                if block.get("kind") != "activity":
                    blocks.append(block)
                    continue
                activity = CoursewarePublicActivityBlock.model_validate({
                    key: value for key, value in block.items()
                    if key in CoursewarePublicActivityBlock.model_fields
                } | {"selectionMode": block.get("selectionMode") or (
                    "multiple" if isinstance(block.get("answerKey"), list) and len(block["answerKey"]) > 1 else "single"
                )})
                blocks.append(activity.model_dump())
            pages.append(CoursewarePublicPage.model_validate({
                "pageId": page["pageId"], "sectionId": page["sectionId"],
                "pageKind": page["pageKind"], "layout": page["layout"], "title": page["title"],
                "objectiveIds": page.get("objectiveIds", []), "sourceRefs": page.get("sourceRefs", []),
                "attributionText": publication.get("attributionText"),
                "blocks": blocks, "estimatedMinutes": page["estimatedMinutes"],
            }).model_dump())
        return CoursewarePublicDocument.model_validate({
            "coursewareId": courseware_id, "publicationId": publication["publicationId"],
            "version": publication["version"], "subject": snapshot["subject"],
            "title": snapshot["title"], "sourceTitle": publication.get("sourceTitle"),
            "sourceUrl": publication.get("sourceUrl"), "sourceLicense": snapshot.get("sourceLicense"),
            "attributionText": publication.get("attributionText"),
            "sourceDistributionScope": snapshot.get("sourceDistributionScope", publication["distributionScope"]),
            "durationMinutes": snapshot["durationMinutes"], "sections": snapshot["sections"],
            "pages": pages, "assets": assets, "status": "published",
        }).model_dump()

    def attempt(self, courseware_id: str, *, learner_id: str, request: CoursewareAttemptRequest) -> dict[str, Any]:
        publication = self._load_visible_publication(courseware_id, request.publicationId, require_public_scope=True)
        snapshot = publication["snapshot"]
        activity = next((block for page in snapshot.get("pages", []) for block in page.get("blocks", [])
                         if block.get("kind") == "activity" and block.get("activityId") == request.activityId), None)
        if not activity:
            raise LookupError("互动活动不存在")
        attempt = self.store.save_attempt({
            "attemptId": uuid.uuid4().hex, "publicationId": request.publicationId,
            "coursewareId": courseware_id, "learnerId": learner_id,
            "activityId": request.activityId, "commandId": request.commandId,
            "response": request.response, "assessment": assess_activity(activity, request.response),
            "feedback": "作答已记录。", "createdAt": time.time(),
        })
        return {key: attempt[key] for key in ("attemptId", "publicationId", "activityId", "assessment", "feedback", "createdAt")}

    def _assert_publication_visible(self, courseware_id: str, publication: dict[str, Any]) -> None:
        """Retain immutable history while withdrawing delivery after parent deletion."""
        document = self.store.load_document(courseware_id)
        chapter = self.chapters.store.load_chapter(str(publication["snapshot"].get("chapterId") or ""))
        if (not document or document.get("deletedAt") or document.get("status") == "deleted"
                or not chapter or chapter.get("deletedAt")):
            raise LookupError("课件不存在")

    def delete_draft(self, courseware_id: str, *, expected_record_version: int) -> dict[str, str]:
        chapter, source, document = self._document(courseware_id)
        if int(document["recordVersion"]) != expected_record_version:
            raise ValueError("课件已更新，请刷新后重试")
        if document.get("publicationId") or document.get("status") == "published":
            raise ValueError("已发布课件不可删除")
        if any(item.get("status") == "published" for item in document.get("publications", [])):
            raise ValueError("已有不可变发布版本的课件不可删除")
        now = time.time()
        document.update({"status": "deleted", "generationStatus": "cancelled", "updatedAt": now})
        self._save_document_record(
            chapter["chapterId"], courseware_id, source["sourceRevisionId"], document,
            status="deleted", expected_version=expected_record_version, deleted_at=now,
        )
        if document.get("generationJobId"):
            self.jobs.request_cancel(document["generationJobId"])
        return {"coursewareId": courseware_id, "status": "deleted"}
