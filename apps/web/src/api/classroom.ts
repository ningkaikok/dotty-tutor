import { apiGet, apiSend, enc, qs } from "./client";
import type {
  AssignmentPlan, AssignmentSummary, ClassDashboard, ClassDetail, ClassSummary,
  LectureChecklist, RosterEntry, StudentAssignment,
} from "../types/classroom";

export const loadRoster = () => apiGet<{ items: RosterEntry[] }>("/api/learners").then((p) => p.items);
export const loadClasses = () => apiGet<{ items: ClassSummary[] }>("/api/classes").then((p) => p.items);
export const loadClass = (classId: string) => apiGet<ClassDetail>(`/api/classes/${enc(classId)}`);
export const createClass = (input: { name: string; subject?: string; gradeBand?: string }) => apiSend<ClassDetail>("POST", "/api/classes", input);

export const addClassMember = async (classId: string, input: { learnerId: string; displayName: string }): Promise<void> => {
  await apiSend("POST", `/api/classes/${enc(classId)}/members`, input);
};

export const createAssignment = (
  classId: string,
  input: { planId: string; publicationId: string; title?: string; dueAt?: number | null; sourceFingerprint: string; confirmWarnings: boolean },
) => apiSend<AssignmentSummary>("POST", `/api/classes/${enc(classId)}/assignments`, input);

export const createAssignmentPlan = (classId: string, publicationId: string) =>
  apiSend<AssignmentPlan>("POST", `/api/classes/${enc(classId)}/assignment-plans`, { publicationId });

export const loadAssignmentPlan = (classId: string, planId: string) =>
  apiGet<AssignmentPlan>(`/api/classes/${enc(classId)}/assignment-plans/${enc(planId)}`);

export const createPersonalizedAssignment = (classId: string, planId: string, questionCount: number) =>
  apiSend<AssignmentPlan>("POST", `/api/classes/${enc(classId)}/assignment-plans/${enc(planId)}/personalized`, { questionCount });

export const loadStudentAssignments = (learnerId: string) =>
  apiGet<{ learnerId: string; items: StudentAssignment[] }>(`/api/assignments${qs({ learnerId })}`).then((p) => p.items);

export const loadClassDashboard = (classId: string, assignmentId?: string) =>
  apiGet<ClassDashboard>(`/api/classes/${enc(classId)}/dashboard${qs({ assignmentId })}`);

export const loadLectureChecklist = (classId: string, assignmentId: string, limit = 5) =>
  apiGet<LectureChecklist>(`/api/classes/${enc(classId)}/assignments/${enc(assignmentId)}/lecture-checklist${qs({ limit })}`);

export const recordTeacherReview = async (
  classId: string,
  assignmentId: string,
  input: {
    learnerId: string; questionId?: string; knowledgePointId?: string;
    action: "reviewed" | "overturned" | "mastery_override";
    masteryScore?: number; correctedAssessment?: "correct" | "partial" | "incorrect"; note?: string;
  },
): Promise<void> => {
  await apiSend("POST", `/api/classes/${enc(classId)}/assignments/${enc(assignmentId)}/reviews`, input);
};
