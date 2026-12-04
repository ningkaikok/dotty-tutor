import { apiGet, apiSend, enc, qs } from "./client";
import { currentLearnerId } from "./identity";
import type { components } from "../types/generated/api";

export type CoursewareReadingPosition = Required<components["schemas"]["CoursewareReadingPosition"]>;
export type CoursewareUnitLesson = Required<Omit<components["schemas"]["CoursewareUnitLesson"], "progress">> & {
  progress: CoursewareReadingPosition | null;
};
export type CoursewareUnit = Omit<components["schemas"]["CoursewareUnit"], "lessons" | "resume"> & {
  lessons: CoursewareUnitLesson[]; resume: CoursewareReadingPosition | null;
};

const learnerQs = (learnerId = currentLearnerId()) => qs({ learnerId });

export const listCoursewareUnits = (learnerId: string, signal?: AbortSignal) =>
  apiGet<{ items: CoursewareUnit[] }>(`/api/courseware-units${learnerQs(learnerId)}`, signal);

export const loadCoursewareUnit = (coursewareId: string, role: "teacher" | "student", learnerId: string, signal?: AbortSignal) =>
  apiGet<CoursewareUnit>(`/api/courseware/${enc(coursewareId)}/${role === "teacher" ? "teaching-unit" : "unit"}${learnerQs(learnerId)}`, signal);

export const loadChapterCoursewareUnit = (chapterId: string, signal?: AbortSignal) =>
  apiGet<CoursewareUnit>(`/api/chapters/${enc(chapterId)}/courseware-unit`, signal);

export const saveCoursewarePosition = (coursewareId: string, input: components["schemas"]["CoursewarePositionSave"], learnerId: string) =>
  apiSend<CoursewareReadingPosition>("PUT", `/api/courseware/${enc(coursewareId)}/progress${learnerQs(learnerId)}`, input);
