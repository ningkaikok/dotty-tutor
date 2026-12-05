import type { MistakeEvidence, VariationExercise } from "../types/practice";
import { apiGet, apiSend, qs } from "./client";
import { currentLearnerId } from "./identity";

export const listVariations = (mistakeId: string, learnerId: string = currentLearnerId()) =>
  apiGet<{ items: VariationExercise[] }>(`/api/mistakes/${mistakeId}/variations${qs({ learnerId })}`).then((r) => r.items);

export const createVariation = (mistakeId: string, learnerId: string = currentLearnerId()) =>
  apiSend<VariationExercise>("POST", `/api/mistakes/${mistakeId}/variations${qs({ learnerId })}`);

export const answerVariation = (
  variationId: string,
  input: { attemptId?: string; content: string; interactionResult: Record<string, unknown> },
) => apiSend<VariationExercise>("POST", `/api/variations/${variationId}/answer`, input);

export const loadMistakeEvidence = (mistakeId: string, learnerId: string = currentLearnerId()) =>
  apiGet<MistakeEvidence>(`/api/mistakes/${mistakeId}/evidence${qs({ learnerId })}`);
