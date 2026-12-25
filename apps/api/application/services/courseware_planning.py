"""Courseware planning lifecycle: coverage, plan creation, generation, editing, and approval."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

from application.job_worker import JobCancelled, JobExecutionContext, TerminalJobError
from application.services.courseware_base import WHOLE_BOOK_AUDIT_KEYS
from application.services.courseware_plan_validation import CoursewareWholeBookPlanMixin
from domain.contracts.courseware import (
    CoursewareDocument,
    CoursewarePlan,
    CoursewarePlanCreate,
    CoursewarePlanDraftOutput,
    CoursewarePlanEdit,
)
from domain.contracts.whole_book import WholeBookPlanDraftOutput
from domain.courseware.batches import batches_after_supplement, retained_page_ranges
from domain.courseware.model_output import generation_schema
from infrastructure.runtime.job_snapshot import (
    current_job_runtime_snapshot,
    use_job_runtime_snapshot,
)
from infrastructure.runtime.model_runtime import ModelSelection


class CoursewarePlanningMixin(CoursewareWholeBookPlanMixin):
    """Plan courseware units from frozen chapter revisions and spawn page jobs."""

    def get_coverage(self, chapter_id: str, *, verify_source_file: bool = True) -> dict[str, Any]:
        """Report complete-unit physical-page gaps without asserting teaching quality."""
        from application.services.courseware_coverage import coverage_report

        chapter, source = self._chapter(chapter_id, verify_source_file=verify_source_file)
        return coverage_report(chapter, source, self.store)

    def get_completion(self, chapter_id: str, *, max_pages_per_batch: int = 5) -> dict[str, Any]:
        """Suggest missing ranges while source and chapter identity remain guarded."""
        from application.services.courseware_completion import completion_report
        from application.services.courseware_coverage import coverage_report

        # Reuse the mutation serialization boundary only to stabilize reads. No
        # plan, job, review, or publication is created by this preparation API.
        with self.chapters.store.chapter_lock(chapter_id):
            with self.store.atomic():
                chapter, source = self._chapter(chapter_id, lock=True)
                blocked = []
                for number in range(int(source["pageStart"]), int(source["pageEnd"]) + 1):
                    try:
                        self._selected_pages(source, number, number)
                    except ValueError:
                        blocked.append(number)
                plan = self.store.load_plan(chapter_id)
                documents = [item for item in self.store.list_documents(chapter_id)
                             if not item.get("deletedAt") and item.get("status") != "deleted"]
                current_records = [item for item in ([plan] if plan else []) + documents
                                   if item.get("sourceRevisionId") == source["sourceRevisionId"]]
                active = False
                for item in current_records:
                    job = self.jobs.get_job(item["generationJobId"]) if self.jobs is not None and item.get("generationJobId") else None
                    active = active or (
                        job.get("status") in {"queued", "running"} if job
                        else item.get("generationStatus") in {"queued", "running"}
                    )
                return completion_report(
                    chapter, source, coverage_report(chapter, source, self.store),
                    plan=plan, blocked_pages=blocked, active_generation=active,
                    max_pages_per_batch=max_pages_per_batch,
                )

    def get_plan(self, chapter_id: str) -> dict[str, Any] | None:
        chapter, source = self._chapter(chapter_id)
        plan = self.store.load_plan(chapter_id)
        if plan and plan.get("sourceRevisionId") != source["sourceRevisionId"]:
            plan = {**plan, "status": "superseded"}
        return plan

    def create_plan(
        self,
        chapter_id: str,
        request: CoursewarePlanCreate,
        *,
        idempotency_key: str | None = None,
        whole_book: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        profile = self.profiles.get(request.subject)
        template = self._prompt(profile.plan_prompt_id)
        request_hash_source = (
            json.dumps(
                {"request": request.model_dump(mode="json"), "wholeBook": whole_book},
                sort_keys=True, ensure_ascii=False, separators=(",", ":"),
            )
            if whole_book else request.model_dump_json()
        )
        request_hash = hashlib.sha256(request_hash_source.encode()).hexdigest()
        command_key = (idempotency_key or request_hash).strip()[:128]
        job_key = f"courseware-plan:{chapter_id}:{command_key}"
        now = time.time()
        with self.chapters.store.chapter_lock(chapter_id):
            with self.store.atomic() as connection:
                # Re-read and lock inside the write transaction. A revision or
                # deletion after the optimistic request read must not be planned.
                chapter, source = self._chapter(chapter_id, subject=request.subject, lock=True)
                if int(chapter["recordVersion"]) != request.expectedRecordVersion:
                    raise ValueError("教材章节已更新，请刷新后重新规划")
                page_start = request.pageStart if request.pageStart is not None else int(source["pageStart"])
                page_end = request.pageEnd if request.pageEnd is not None else int(source["pageEnd"])
                pages = self._selected_pages(
                    source, page_start, page_end, allow_empty_candidates=bool(whole_book),
                )
                if len(pages) > 30:
                    raise ValueError("一次规划最多选择 30 个物理页；请按教学范围拆分课时")
                source_json = self._source_view(source, pages)
                if len(json.dumps(source_json, ensure_ascii=False, separators=(",", ":"))) > 80_000:
                    raise ValueError("所选来源范围过长，请选择更小的完整教学范围")
                existing = self.store.load_plan(chapter_id, lock=True)
                retained_batches = (
                    self._supplement_batches(chapter, source, existing, page_start, page_end)
                    if request.supplement else []
                )
                existing_version = int(existing.get("recordVersion", 0)) if existing else 0
                next_plan_version = (int(existing.get("planVersion", 0)) if existing else 0) + 1
                next_record_version = existing_version + 1
                job_id = uuid.uuid4().hex
                payload = {
                    "chapterId": chapter_id, "chapterVersion": int(chapter["recordVersion"]),
                    "sourceRevisionId": source["sourceRevisionId"], "pageStart": page_start,
                    "pageEnd": page_end, "sourcePages": source_json["pages"],
                    "audience": request.audience, "languagePolicy": request.languagePolicy,
                    "durationMinutes": request.durationMinutes, "requestedObjectives": request.objectives,
                    "expectedPlanRecordVersion": next_record_version, "planVersion": next_plan_version,
                    "runtimeSnapshot": current_job_runtime_snapshot(),
                    "autoGeneratePages": request.autoGeneratePages,
                    "autoPublish": request.autoPublish,
                    **({"wholeBook": {
                        "runId": str(whole_book["runId"]),
                        "batchIndex": int(whole_book["batchIndex"]),
                        "pageBudget": min(45, max(1, int(whole_book["pageBudget"]))),
                    }} if whole_book else {}),
                    "frozenTemplate": self._frozen_template(template), "requestHash": request_hash,
                }
                previous_job = self.jobs.get_by_idempotency_key(job_key, connection=connection, lock=True)
                if previous_job:
                    if (previous_job.get("payload") or {}).get("requestHash") != request_hash:
                        raise ValueError("幂等键已用于不同课件规划请求")
                    current_plan = self.store.load_plan(chapter_id)
                    if current_plan and current_plan.get("generationJobId") == previous_job["jobId"]:
                        return {"plan": current_plan, "job": self._job_summary(previous_job)}
                    raise ValueError("规划幂等命令已被更新版本取代，请刷新")
                if existing and existing.get("sourceRevisionId") == source["sourceRevisionId"] and existing.get("requestHash") == request_hash:
                    related = self.jobs.get_job(existing.get("generationJobId")) if existing.get("generationJobId") else None
                    if not related or related.get("status") not in {"failed", "cancelled"}:
                        return {"plan": existing, "job": self._job_summary(related)}
                if existing and existing.get("generationJobId"):
                    previous = self.jobs.get_job(str(existing["generationJobId"]))
                    if previous and previous.get("status") in {"queued", "running"}:
                        self.jobs.request_cancel(previous["jobId"], connection=connection)
                plan_payload = CoursewarePlan.model_validate({
                    "chapterId": chapter_id, "sourceRevisionId": source["sourceRevisionId"],
                    "pageStart": page_start, "pageEnd": page_end, "subject": request.subject,
                    "audience": request.audience, "languagePolicy": request.languagePolicy,
                    "objectives": [], "requestedObjectives": request.objectives, "sessions": [],
                    "coverageMap": {}, "status": "draft", "planVersion": next_plan_version,
                    "recordVersion": max(1, next_record_version), "generationJobId": job_id,
                    "generationStatus": "queued", "coursewareIds": [], "requestHash": request_hash,
                    "generationAudit": {"automaticGeneration": request.autoGeneratePages, "automaticPublication": request.autoPublish},
                    "retainedBatches": retained_batches,
                    "createdAt": existing.get("createdAt", now) if existing else now, "updatedAt": now,
                }).model_dump()
                saved_plan = self.store.save_record(
                    record_id=f"plan:{chapter_id}", record_type="plan", chapter_id=chapter_id,
                    courseware_id=None, source_revision_id=source["sourceRevisionId"],
                    payload=plan_payload, status="draft", expected_version=existing_version,
                    connection=connection,
                )
                job = self.jobs.create_job(
                    "courseware.plan.generate", payload, job_id=job_id, max_attempts=2,
                    idempotency_key=job_key, connection=connection, reject_payload_mismatch=True,
                )
                return {"plan": saved_plan, "job": self._job_summary(job)}

    def _supplement_batches(
        self, chapter: dict[str, Any], source: dict[str, Any], existing: dict[str, Any] | None,
        page_start: int, page_end: int,
    ) -> list[dict[str, Any]]:
        """Validate a supplement range and return the batches it must retain."""
        from application.services.courseware_coverage import coverage_report

        revision = source["sourceRevisionId"]
        current = existing if existing and existing.get("sourceRevisionId") == revision else None
        if current and current.get("status") != "approved":
            raise ValueError("当前规划尚未确认，请先确认或修改当前规划后再补齐其余原页")
        coverage = coverage_report(chapter, source, self.store)
        claimed = (set(coverage["plannedPages"]) | set(coverage["generatedPages"])
                   | set(coverage["publishedPages"]) | retained_page_ranges(current))
        if current:
            claimed.update(range(int(current["pageStart"]), int(current["pageEnd"]) + 1))
        overlap = sorted(claimed & set(range(page_start, page_end + 1)))
        if overlap:
            shown = "、".join(str(number) for number in overlap[:10])
            raise ValueError(f"补齐范围包含已规划、已生成或已发布的原页（{shown}），请只选择尚未覆盖的原页")
        return batches_after_supplement(current, revision)

    def run_plan_generation(
        self, payload: dict[str, Any], cancellation_check: Any, context: JobExecutionContext,
    ) -> dict[str, Any]:
        chapter, current_source = self._chapter(str(payload["chapterId"]))
        if int(chapter["recordVersion"]) != int(payload["chapterVersion"]):
            raise TerminalJobError("教材章节已变化，旧规划未写入")
        if current_source["sourceRevisionId"] != payload["sourceRevisionId"]:
            raise TerminalJobError("教材来源已变化，旧规划未写入")
        pages = self._selected_pages(
            current_source, int(payload["pageStart"]), int(payload["pageEnd"]),
            allow_empty_candidates=bool(payload.get("wholeBook")),
        )
        existing_plan = self.store.load_plan(str(payload["chapterId"]))
        if (existing_plan and existing_plan.get("generationJobId") == context.job_id
                and existing_plan.get("generationStatus") == "completed"):
            if existing_plan.get("status") in {"awaiting_confirmation", "approved"}:
                return self._finish_plan_generation(payload, existing_plan, cancellation_check, context)
            if payload.get("wholeBook") and existing_plan.get("status") == "draft" and self._whole_book_dispositions(existing_plan):
                return {"chapterId": payload["chapterId"], "planVersion": existing_plan["planVersion"], "status": "completed_non_instructional"}
        if cancellation_check():
            raise JobCancelled()
        source_view = {"sourceRevisionId": current_source["sourceRevisionId"], "pages": payload["sourcePages"]}
        template = self._template_from_payload(payload["frozenTemplate"])
        prompt = template.render(
            chapter=json.dumps({"title": chapter["title"], "subject": chapter["subject"],
                                "pageStart": payload["pageStart"], "pageEnd": payload["pageEnd"]}, ensure_ascii=False),
            audience=payload["audience"], language_policy=payload["languagePolicy"],
            duration_minutes=payload["durationMinutes"],
            objectives=json.dumps(payload["requestedObjectives"], ensure_ascii=False),
            source=json.dumps(source_view, ensure_ascii=False),
        )
        raw_whole_book = payload.get("wholeBook")
        whole_book = raw_whole_book if isinstance(raw_whole_book, dict) else None
        whole_book_page_budget = int(whole_book["pageBudget"]) if whole_book else 45
        if whole_book:
            prompt += (
                "\nWHOLE-BOOK PAGE LEDGER: return pageDispositions for every physical page in this batch, exactly once. "
                "For instructional material use disposition=covered and cite that page from at least one session page. "
                "Only skip a clearly non-instructional cover/title, table of contents, copyright/legal notice, blank page, "
                "or index/glossary; provide its matching reason code and a short explanation. Do not skip an instructional "
                "page to save space. If the entire batch contains only those non-instructional pages, return empty "
                "objectives, sessions, and coverageMap with all pages explicitly skipped. Keep authored session pages "
                f"within the fixed budget of {whole_book_page_budget}.\n"
            )
        plan_output_model = WholeBookPlanDraftOutput if whole_book else CoursewarePlanDraftOutput
        schema = generation_schema(plan_output_model, source=current_source, pages=pages,
            asset_ids=[str(asset["assetId"]) for asset in self._source_assets(current_source, pages)])
        selection = payload["runtimeSnapshot"]["generation"]
        with use_job_runtime_snapshot(payload):
            draft, run = self.runtime.generate_json(
                prompt, schema, max_tokens=6500, task="courseware_plan_generation",
                selection=ModelSelection(selection["provider"], selection["model"]),
            )
        whole_book_output = WholeBookPlanDraftOutput.model_validate(draft) if whole_book else None
        parsed = CoursewarePlanDraftOutput.model_validate({
            key: draft.get(key) for key in ("objectives", "sessions", "coverageMap")
        }) if whole_book_output and (whole_book_output.objectives or whole_book_output.sessions or whole_book_output.coverageMap) else (
            CoursewarePlanDraftOutput.model_validate(draft) if not whole_book else None
        )
        dispositions: list[dict[str, Any]] = []
        if whole_book_output:
            dispositions = self._validate_whole_book_plan(
                whole_book_output, current_source, pages,
                page_budget=whole_book_page_budget,
                chapter_id=str(chapter["chapterId"]),
            )
            if parsed is None:
                return self._save_whole_book_skipped_plan(
                    payload, current_source, context, run, dispositions,
                )
        if parsed is None:
            raise ValueError("教学规划没有目标、课时或可用来源覆盖")
        self._validate_plan_output_refs(
            parsed.objectives, parsed.sessions, parsed.coverageMap, current_source, pages,
            missing_objective_error="规划页面引用了不存在的教学目标",
        )
        current_plan = self.store.load_plan(str(payload["chapterId"]))
        if current_plan is None:
            raise TerminalJobError("课件规划草稿不存在")
        audit = self._runtime_audit(run, payload["frozenTemplate"])
        if whole_book_output:
            audit.update(self._whole_book_audit_fields(
                dispositions, page_budget=whole_book_page_budget, source=current_source,
                generated_page_count=sum(
                    len(section.get("pages", []))
                    for session in draft.get("sessions", [])
                    for section in session.get("sections", [])
                ),
            ))
        audit.update({
            "timingDerivedFromPages": True,
            "minimumTimingAdjusted": any(
                sum(int(page.get("estimatedMinutes", 0)) for section in session.get("sections", []) for page in section.get("pages", [])) < 10
                for session in draft.get("sessions", [])
            ),
            "automaticGeneration": bool(payload.get("autoGeneratePages")),
            "automaticPublication": bool(payload.get("autoPublish")),
        })
        result = {
            **current_plan,
            "objectives": [item.model_dump() for item in parsed.objectives],
            "sessions": [item.model_dump() for item in parsed.sessions],
            "coverageMap": {key: [ref.model_dump() for ref in refs] for key, refs in parsed.coverageMap.items()},
            "status": "awaiting_confirmation",
            "generationStatus": "completed",
            "planVersion": int(payload["planVersion"]),
            "generationAudit": audit,
            "updatedAt": time.time(),
        }
        validated = CoursewarePlan.model_validate(result).model_dump()
        saved = self.store.checkpoint_plan(
            context=context,
            chapter_id=str(payload["chapterId"]),
            chapter_version=int(payload["chapterVersion"]),
            source_revision_id=str(payload["sourceRevisionId"]),
            expected_plan_record_version=int(payload["expectedPlanRecordVersion"]),
            plan=validated,
            now=time.time(),
        )
        return self._finish_plan_generation(payload, saved, cancellation_check, context)

    def _finish_plan_generation(
        self, payload: dict[str, Any], plan: dict[str, Any], cancellation_check: Any, context: JobExecutionContext,
    ) -> dict[str, Any]:
        """Automatic mode advances validated outlines; generated pages remain unreviewed."""
        if payload.get("autoGeneratePages"):
            if cancellation_check():
                raise JobCancelled()
            with use_job_runtime_snapshot(payload):
                approved = self.approve_plan(
                    str(payload["chapterId"]), plan_version=int(plan["planVersion"]),
                    expected_record_version=int(plan["recordVersion"]),
                    command_id=f"auto-plan-{plan['generationJobId']}", execution_context=context,
                )
            plan = approved["plan"]
        return {"chapterId": payload["chapterId"], "planVersion": plan["planVersion"], "status": plan["status"]}

    def edit_plan(self, chapter_id: str, edit: CoursewarePlanEdit) -> dict[str, Any]:
        with self.chapters.store.chapter_lock(chapter_id):
            with self.store.atomic() as connection:
                _, source = self._chapter(chapter_id, lock=True)
                plan = self.store.load_plan(chapter_id, lock=True)
                if not plan:
                    raise LookupError("课件规划不存在")
                if int(plan["recordVersion"]) != edit.expectedRecordVersion:
                    raise ValueError("课件规划已更新，请刷新后重新编辑")
                if plan["sourceRevisionId"] != source["sourceRevisionId"]:
                    raise ValueError("教材来源已变化，请重新生成规划")
                start = edit.pageStart if edit.pageStart is not None else int(plan["pageStart"])
                end = edit.pageEnd if edit.pageEnd is not None else int(plan["pageEnd"])
                skipped_pages, selected_pages = self._record_selected_pages(plan, source, start, end)
                if len(selected_pages) > 30:
                    raise ValueError("一次规划最多选择 30 个物理页；请拆分教学范围")
                if retained_page_ranges(plan) & set(range(start, end + 1)):
                    raise ValueError("规划范围不能包含已保留课时的原页；请只编辑本次补齐的页段")
                self._validate_refs(edit.objectives, source, selected_pages)
                self._validate_refs(edit.sessions, source, selected_pages)
                self._reject_references_to_skipped_pages(
                    [item.model_dump() for item in edit.objectives] + [item.model_dump() for item in edit.sessions],
                    skipped_pages,
                )
                coverage = {
                    item.objectiveId: [ref.model_dump() for ref in item.sourceRefs]
                    for item in edit.objectives
                }
                old_jobs = [str(plan["generationJobId"])] if plan.get("generationJobId") else []
                for courseware_id in plan.get("coursewareIds", []):
                    old_doc = self.store.load_document(str(courseware_id), lock=True)
                    if old_doc and old_doc.get("generationJobId"):
                        old_jobs.append(str(old_doc["generationJobId"]))
                for job_id in old_jobs:
                    self.jobs.request_cancel(job_id, connection=connection)
                plan.update({
                    "pageStart": start, "pageEnd": end,
                    "audience": edit.audience, "languagePolicy": edit.languagePolicy,
                    "objectives": [item.model_dump() for item in edit.objectives],
                    "sessions": [item.model_dump() for item in edit.sessions],
                    "coverageMap": coverage, "status": "awaiting_confirmation",
                    "generationStatus": "completed", "generationJobId": None,
                    "approvalCommandId": None, "coursewareIds": [],
                    "planVersion": int(plan["planVersion"]) + 1, "updatedAt": time.time(),
                })
                validated = CoursewarePlan.model_validate(plan).model_dump()
                return self.store.save_record(
                    record_id=f"plan:{chapter_id}", record_type="plan", chapter_id=chapter_id,
                    courseware_id=None, source_revision_id=source["sourceRevisionId"],
                    payload=validated, status="awaiting_confirmation",
                    expected_version=edit.expectedRecordVersion, connection=connection,
                )

    def approve_plan(self, chapter_id: str, *, plan_version: int, expected_record_version: int,
                     command_id: str, execution_context: JobExecutionContext | None = None) -> dict[str, Any]:
        with self.chapters.store.chapter_lock(chapter_id):
            with self.store.atomic() as connection:
                if execution_context is not None:
                    from sqlalchemy import select

                    from persistence.schema import background_jobs

                    live = connection.execute(select(background_jobs.c.job_id).where(
                        background_jobs.c.job_id == execution_context.job_id,
                        background_jobs.c.status == "running",
                        background_jobs.c.lease_owner == execution_context.worker_id,
                        background_jobs.c.attempt_count == execution_context.attempt_count,
                        background_jobs.c.lease_expires_at > time.time(),
                        background_jobs.c.cancel_requested.is_(False),
                    ).with_for_update()).scalar_one_or_none()
                    if live is None:
                        raise TerminalJobError("自动规划任务已过期或取消，不创建页面任务")
                chapter, source = self._chapter(chapter_id, lock=True)
                plan = self.store.load_plan(chapter_id, lock=True)
                if not plan:
                    raise LookupError("课件规划不存在")
                if plan["sourceRevisionId"] != source["sourceRevisionId"]:
                    raise ValueError("教材来源已变化，请重新生成规划")
                if plan["status"] == "approved" and int(plan["planVersion"]) == plan_version:
                    if plan.get("approvalCommandId") != command_id:
                        raise ValueError("此规划版本已被其他确认命令批准")
                    docs = [item for item in self.store.list_documents(chapter_id) if item.get("coursewareId") in plan.get("coursewareIds", [])]
                    return {"plan": plan, "documents": docs, "jobs": [self._job_summary(self.jobs.get_job(item.get("generationJobId"))) for item in docs]}
                if int(plan["recordVersion"]) != expected_record_version or int(plan["planVersion"]) != plan_version:
                    raise ValueError("规划版本已变化，请刷新后确认")
                if plan["status"] != "awaiting_confirmation":
                    raise ValueError("只有待教师确认的规划可以确认")
                if not plan.get("objectives") or not plan.get("sessions"):
                    raise ValueError("确认前必须包含教学目标、课时与页面")
                if set(plan.get("coverageMap", {})) != {item["objectiveId"] for item in plan["objectives"]}:
                    raise ValueError("每个教学目标都必须有来源覆盖")
                _, pages = self._record_selected_pages(plan, source)
                self._validate_refs(plan["coverageMap"], source, pages)
                self._validate_refs(plan["sessions"], source, pages)
                profile = self.profiles.get(str(plan["subject"]))
                template_data = self._frozen_template(self._prompt(profile.page_prompt_id))
                plan_audit = plan.get("generationAudit") or {}
                document_audit: dict[str, Any] = (
                    {key: plan_audit.get(key) for key in WHOLE_BOOK_AUDIT_KEYS}
                    if plan_audit.get("wholeBookPageDispositions") else {}
                )
                now = time.time()
                documents: list[dict[str, Any]] = []
                jobs: list[dict[str, Any]] = []
                for session in plan["sessions"]:
                    session_page_numbers = {
                        int(ref["page"])
                        for section in session["sections"]
                        for outline in section["pages"]
                        for ref in outline["sourceRefs"]
                    }
                    assets = self._source_assets(source, [page for page in pages if int(page["page"]) in session_page_numbers])
                    if len(assets) > 200:
                        raise ValueError("单个课时的来源素材超过 200 项，请拆分课时或减少来源区域后重新确认规划")
                    courseware_id = uuid.uuid4().hex
                    sections = []
                    outline_pages = []
                    for section in session["sections"]:
                        page_ids = []
                        for outline in section["pages"]:
                            page_ids.append(outline["pageId"])
                            outline_pages.append({**outline, "sectionId": section["sectionId"]})
                        sections.append({
                            "sectionId": section["sectionId"], "title": section["title"],
                            "purpose": section.get("purpose", ""),
                            "estimatedMinutes": section["estimatedMinutes"], "pageIds": page_ids,
                        })
                    job_id = uuid.uuid4().hex
                    doc = CoursewareDocument.model_validate({
                        "coursewareId": courseware_id, "chapterId": chapter_id, "planVersion": plan_version,
                        "sourceRevisionId": source["sourceRevisionId"],
                        "pageStart": int(plan["pageStart"]), "pageEnd": int(plan["pageEnd"]),
                        "sourceTitle": source.get("sourceTitle") or chapter["title"],
                        "sourceUrl": source.get("sourceUrl"), "sourceLicense": source.get("license"),
                        "attributionText": source.get("attributionText"),
                        "sourceDistributionScope": source.get("distributionScope") or "private",
                        "subject": plan["subject"], "audience": plan["audience"], "languagePolicy": plan["languagePolicy"],
                        "title": session["title"], "durationMinutes": session["durationMinutes"],
                        "sections": sections,
                        "pages": [{
                            "pageId": outline["pageId"], "sectionId": outline["sectionId"],
                            "pageKind": outline["pageKind"], "layout": outline["layout"],
                            "title": outline["title"], "objectiveIds": outline.get("objectiveIds", []),
                            "sourceRefs": outline["sourceRefs"], "attributionText": source.get("attributionText"),
                            "blocks": [], "teacherNotes": "", "revealSteps": [],
                            "estimatedMinutes": outline["estimatedMinutes"], "generationStatus": "queued",
                            "reviewStatus": "pending", "version": 1,
                        } for outline in outline_pages],
                        "assets": assets, "reviewIssues": [], "recordVersion": 1,
                        "status": "draft", "generationStatus": "queued", "sourceReadiness": "ready",
                        "reviewStatus": "pending", "publicationId": None, "generationJobId": job_id,
                        "reviewRecords": [],
                        "automation": {"status": "generating"} if plan_audit.get("automaticPublication") else None,
                        "generationAudit": document_audit, "createdAt": now, "updatedAt": now,
                    }).model_dump()
                    saved_doc = self._save_document_record(
                        chapter_id, courseware_id, source["sourceRevisionId"], doc,
                        status="draft", expected_version=0, connection=connection,
                    )
                    job_payload = {
                        "chapterId": chapter_id, "chapterVersion": int(chapter["recordVersion"]),
                        "sourceRevisionId": source["sourceRevisionId"], "planVersion": plan_version,
                        "coursewareId": courseware_id, "documentVersion": int(saved_doc["recordVersion"]),
                        "pageIds": [item["pageId"] for item in outline_pages],
                        "pageVersions": {item["pageId"]: int(item["version"]) for item in saved_doc["pages"]},
                        "sourcePages": self._source_view(source, pages)["pages"],
                        "sourceAssets": {
                            item["pageId"]: self._assets_for_page(assets, {int(ref["page"]) for ref in item.get("sourceRefs", [])})
                            for item in outline_pages
                        },
                        "objectives": plan["objectives"], "audience": plan["audience"],
                        "languagePolicy": plan["languagePolicy"], "frozenTemplate": template_data,
                        "runtimeSnapshot": current_job_runtime_snapshot(),
                    }
                    job = self.jobs.create_job(
                        "courseware.document.generate", job_payload, job_id=job_id,
                        idempotency_key=f"courseware-document:{courseware_id}:plan:{plan_version}",
                        max_attempts=2, connection=connection, reject_payload_mismatch=True,
                    )
                    documents.append(saved_doc)
                    summary = self._job_summary(job)
                    if summary is None:
                        raise RuntimeError("课件页面生成任务创建失败")
                    jobs.append(summary)
                plan["status"] = "approved"
                plan["approvalCommandId"] = command_id
                plan["coursewareIds"] = list(dict.fromkeys([*plan.get("coursewareIds", []), *[item["coursewareId"] for item in documents]]))
                plan["updatedAt"] = now
                saved_plan = self.store.save_record(
                    record_id=f"plan:{chapter_id}", record_type="plan", chapter_id=chapter_id,
                    courseware_id=None, source_revision_id=source["sourceRevisionId"],
                    payload=plan, status="approved", expected_version=expected_record_version,
                    connection=connection,
                )
                return {"plan": saved_plan, "documents": documents, "jobs": jobs}
