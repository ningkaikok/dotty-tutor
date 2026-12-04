import type { LearningProgress, ReviewTask, StructuredAnswerInput } from "../types/review";
import { apiGet, apiSend, qs } from "./client";
import { currentLearnerId } from "./identity";

export const loadReviews = () => apiGet<{ items: ReviewTask[]; serverTime: number }>(`/api/reviews${qs({ learnerId: currentLearnerId() })}`);
export const loadLearningProgress = () => apiGet<LearningProgress>(`/api/progress${qs({ learnerId: currentLearnerId() })}`);
export const startReview = (taskId: string) => apiSend<ReviewTask>("POST", `/api/reviews/${taskId}/start`);
export const answerReview = (taskId: string, input: StructuredAnswerInput) => apiSend<ReviewTask>("POST", `/api/reviews/${taskId}/answer`, input);
