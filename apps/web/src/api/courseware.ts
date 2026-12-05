import { apiGet, apiSend, enc, qs, type JsonRequest, type JsonResponse } from "./client";
import { currentLearnerId } from "./identity";
import type { components } from "../types/generated/api";

export type CoursewareProfile = components["schemas"]["CoursewareProfileView"];
export type CoursewarePlan = components["schemas"]["CoursewarePlan"];
export type CoursewarePlanCreate = JsonRequest<"create_plan_api_chapters__chapter_id__courseware_plan_post">;
export type CoursewarePlanEdit = JsonRequest<"edit_plan_api_chapters__chapter_id__courseware_plan_put">;
export type CoursewarePageEdit = JsonRequest<"edit_page_api_courseware__courseware_id__pages__page_id__put">;
export type CoursewareDocument = components["schemas"]["CoursewareDocument"];
export type CoursewarePublicDocument = components["schemas"]["CoursewarePublicDocument"];
export type CoursewarePresentation = components["schemas"]["CoursewarePresentation"];
export type CoursewareSourcePreparationInput = JsonRequest<"create_courses_from_upload_api_chapters_from_upload__upload_id__post">;
export type CoursewareCoverage = components["schemas"]["CoursewareCoverage"];
export type CoursewareCompletion = components["schemas"]["CoursewareCompletion"];

export const listCoursewareProfiles = (signal?: AbortSignal) =>
  apiGet<JsonResponse<"list_profiles_api_courseware_profiles_get", 200>>("/api/courseware/profiles", signal);

export const prepareCoursewareSource = (uploadId: string, input: CoursewareSourcePreparationInput, commandId = crypto.randomUUID()) =>
  apiSend<JsonResponse<"create_courses_from_upload_api_chapters_from_upload__upload_id__post", 202>>(
    "POST", `/api/chapters/from-upload/${enc(uploadId)}`, input, { "Idempotency-Key": commandId },
  );

export const loadCoursewarePlan = (chapterId: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_plan_api_chapters__chapter_id__courseware_plan_get", 200>>(`/api/chapters/${enc(chapterId)}/courseware-plan`, signal);

export const createCoursewarePlan = (chapterId: string, input: CoursewarePlanCreate, commandId = crypto.randomUUID()) =>
  apiSend<JsonResponse<"create_plan_api_chapters__chapter_id__courseware_plan_post", 202>>(
    "POST", `/api/chapters/${enc(chapterId)}/courseware-plan`, input, { "Idempotency-Key": commandId },
  );

export const editCoursewarePlan = (chapterId: string, input: CoursewarePlanEdit) =>
  apiSend<JsonResponse<"edit_plan_api_chapters__chapter_id__courseware_plan_put", 200>>("PUT", `/api/chapters/${enc(chapterId)}/courseware-plan`, input);

export const approveCoursewarePlan = (chapterId: string, input: JsonRequest<"approve_plan_api_chapters__chapter_id__courseware_plan_approve_post">) =>
  apiSend<JsonResponse<"approve_plan_api_chapters__chapter_id__courseware_plan_approve_post", 202>>("POST", `/api/chapters/${enc(chapterId)}/courseware-plan/approve`, input);

export const listChapterCourseware = (chapterId: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"list_chapter_documents_api_chapters__chapter_id__courseware_get", 200>>(`/api/chapters/${enc(chapterId)}/courseware`, signal);

export const loadCourseware = (coursewareId: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_document_api_courseware__courseware_id__get", 200>>(`/api/courseware/${enc(coursewareId)}`, signal);

export const editCoursewarePage = (coursewareId: string, pageId: string, input: CoursewarePageEdit) =>
  apiSend<JsonResponse<"edit_page_api_courseware__courseware_id__pages__page_id__put", 200>>("PUT", `/api/courseware/${enc(coursewareId)}/pages/${enc(pageId)}`, input);

export const regenerateCoursewarePage = (
  coursewareId: string, pageId: string,
  input: JsonRequest<"regenerate_page_api_courseware__courseware_id__pages__page_id__regenerate_post">,
) => apiSend<JsonResponse<"regenerate_page_api_courseware__courseware_id__pages__page_id__regenerate_post", 202>>(
  "POST", `/api/courseware/${enc(coursewareId)}/pages/${enc(pageId)}/regenerate`, input,
);

export const reviewCourseware = (coursewareId: string, input: JsonRequest<"review_document_api_courseware__courseware_id__review_post">) =>
  apiSend<JsonResponse<"review_document_api_courseware__courseware_id__review_post", 200>>("POST", `/api/courseware/${enc(coursewareId)}/review`, input);

export const publishCourseware = (coursewareId: string, input: JsonRequest<"publish_api_courseware__courseware_id__publish_post">) =>
  apiSend<JsonResponse<"publish_api_courseware__courseware_id__publish_post", 200>>("POST", `/api/courseware/${enc(coursewareId)}/publish`, input);

export const loadPublishedCourseware = (coursewareId: string, publicationId?: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_published_api_courseware__courseware_id__published_get", 200>>(
    `/api/courseware/${enc(coursewareId)}/published${qs({ publicationId })}`, signal,
  );

export const loadCoursewarePresentation = (coursewareId: string, publicationId?: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_presentation_api_courseware__courseware_id__presentation_get", 200>>(
    `/api/courseware/${enc(coursewareId)}/presentation${qs({ publicationId })}`, signal,
  );

export const submitCoursewareAttempt = (coursewareId: string, input: JsonRequest<"record_attempt_api_courseware__courseware_id__attempts_post">) =>
  apiSend<JsonResponse<"record_attempt_api_courseware__courseware_id__attempts_post", 200>>(
    "POST", `/api/courseware/${enc(coursewareId)}/attempts${qs({ learnerId: currentLearnerId() })}`, input,
  );

export const deleteCoursewareDraft = (coursewareId: string, expectedRecordVersion: number) =>
  apiSend<JsonResponse<"delete_draft_api_courseware__courseware_id__delete", 200>>(
    "DELETE", `/api/courseware/${enc(coursewareId)}${qs({ expectedRecordVersion })}`,
  );

export const loadCoursewareCoverage = (chapterId: string, signal?: AbortSignal) =>
  apiGet<CoursewareCoverage>(`/api/chapters/${enc(chapterId)}/courseware-coverage`, signal);

export const loadCoursewareCompletion = (chapterId: string, maxPagesPerBatch = 5, signal?: AbortSignal) =>
  apiGet<CoursewareCompletion>(`/api/chapters/${enc(chapterId)}/courseware-completion${qs({ maxPagesPerBatch })}`, signal);
