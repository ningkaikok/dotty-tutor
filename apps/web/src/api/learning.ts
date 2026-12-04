import type { MistakeItem } from "../types/mistake";
import type { ExerciseAttemptInput, ExerciseAttemptRecord, LearningSession, MasteryState } from "../types/lesson";
import { apiGet, apiSend, enc } from "./client";

export interface ExerciseAttemptResult {
  attemptId: string; mastery: MasteryState; autoMistake?: MistakeItem | null;
}

export const createLearningSession = (input: { learnerId: string; publicationId: string; assignmentId?: string }) =>
  apiSend<LearningSession>("POST", "/api/learning/sessions", input);

export const loadLearningMastery = (learnerId: string) =>
  apiGet<{ learnerId: string; items: MasteryState[] }>(`/api/learning/mastery/${enc(learnerId)}`).then((p) => p.items);

export const loadLearningSession = (sessionId: string) =>
  apiGet<LearningSession & { attempts: ExerciseAttemptRecord[] }>(`/api/learning/sessions/${sessionId}`);

export const recordExerciseAttempt = (sessionId: string, input: ExerciseAttemptInput) =>
  apiSend<ExerciseAttemptResult>("POST", `/api/learning/sessions/${sessionId}/attempts`, input);

export const syncExerciseAttempts = (sessionId: string, attempts: ExerciseAttemptInput[]) =>
  apiSend<{ sessionId: string; synced: ExerciseAttemptResult[] }>("POST", `/api/learning/sessions/${sessionId}/sync`, { attempts });
