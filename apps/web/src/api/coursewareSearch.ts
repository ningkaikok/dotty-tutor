import { apiGet, apiSend, enc, qs } from "./client";
import type { components } from "../types/generated/api";

export type CoursewareSourceEvidence = components["schemas"]["CoursewareSourceEvidence"];
export type CoursewareSourceExplanation = components["schemas"]["CoursewareSourceExplanation"];

const endpoint = (coursewareId: string) => `/api/courseware/${enc(coursewareId)}/source-search`;

export const searchCoursewareSource = (coursewareId: string, publicationId: string, query: string, signal?: AbortSignal) =>
  apiGet<{ items: CoursewareSourceEvidence[] }>(`${endpoint(coursewareId)}${qs({ publicationId, q: query })}`, signal);

export const explainCoursewareSource = (coursewareId: string, publicationId: string, question: string, signal?: AbortSignal) =>
  apiSend<CoursewareSourceExplanation>("POST", `${endpoint(coursewareId)}/explain`, { publicationId, question }, undefined, signal);
