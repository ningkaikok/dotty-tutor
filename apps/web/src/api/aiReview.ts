import { apiGet, apiSend, enc } from "./client";
import type { components } from "../types/generated/api";

export type CoursewareAiReviewStatus = components["schemas"]["CoursewareAiReviewStatus"];
export type CoursewareAiReviewStart = components["schemas"]["CoursewareAiReviewStart"];
export type AiPageReview = components["schemas"]["AiPageReview"];
export type SourceCaseAiOpinion = components["schemas"]["SourceCaseAiOpinion"];

export const loadCoursewareAiReview = (coursewareId: string, signal?: AbortSignal) =>
  apiGet<CoursewareAiReviewStatus>(`/api/courseware/${enc(coursewareId)}/ai-review`, signal);

export const startCoursewareAiReview = (coursewareId: string, expectedRecordVersion: number) =>
  apiSend<CoursewareAiReviewStart>("POST", `/api/courseware/${enc(coursewareId)}/ai-review`, { expectedRecordVersion });

export const loadSourceCaseAiOpinion = (caseId: string, signal?: AbortSignal) =>
  apiGet<SourceCaseAiOpinion>(`/api/quality-review/cases/${enc(caseId)}/ai-opinion`, signal);

export const requestSourceCaseAiOpinion = (caseId: string, expectedRecordVersion: number) =>
  apiSend<SourceCaseAiOpinion>("POST", `/api/quality-review/cases/${enc(caseId)}/ai-opinion`, { expectedRecordVersion });
