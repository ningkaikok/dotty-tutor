import type { ModelCatalog, ModelProvider, OcrCatalog, OcrProvider, ReviewModelCatalog, TutorModelEvaluation, TutorModelRef } from "../types/runtime";
import { apiSend, enc, GeneratedSuccess, parse } from "./client";

type ModelsResponse = ModelCatalog & GeneratedSuccess<"get_models_api_models_get">;
type SelectedModelsResponse = ModelCatalog & GeneratedSuccess<"select_model_api_models_select_post">;
type OcrResponse = OcrCatalog & GeneratedSuccess<"get_ocr_providers_api_ocr_get">;

export const loadModels = (): Promise<ModelCatalog> => fetch("/api/models").then((r) => parse<ModelsResponse>(r));
export const selectModel = (provider: ModelProvider, model: string, signal?: AbortSignal): Promise<ModelCatalog> =>
  apiSend<SelectedModelsResponse>("POST", "/api/models/select", { provider, model }, undefined, signal);

export const loadTutorModels = () => fetch("/api/tutor-models").then((r) => parse<ModelCatalog>(r));
export const selectTutorModel = (provider: ModelProvider, model: string, signal?: AbortSignal) =>
  apiSend<ModelCatalog>("POST", "/api/tutor-models/select", { provider, model }, undefined, signal);

export const startTutorModelEvaluation = (baseline: TutorModelRef, candidate: TutorModelRef, signal?: AbortSignal) =>
  apiSend<TutorModelEvaluation>("POST", "/api/tutor-model-evaluations", { baseline, candidate }, undefined, signal);

export const loadTutorModelEvaluation = (runId: string, signal?: AbortSignal) =>
  fetch(`/api/tutor-model-evaluations/${enc(runId)}`, { signal }).then((r) => parse<TutorModelEvaluation>(r));

export const loadReviewModels = () => fetch("/api/review-models").then((r) => parse<ReviewModelCatalog>(r));
export const selectReviewModel = (provider: ModelProvider, model: string, signal?: AbortSignal) =>
  apiSend<ReviewModelCatalog>("POST", "/api/review-models/select", { provider, model }, undefined, signal);

export const loadOcrProviders = (): Promise<OcrCatalog> => fetch("/api/ocr").then((r) => parse<OcrResponse>(r));
export const selectOcrProvider = (provider: OcrProvider, signal?: AbortSignal) =>
  apiSend<OcrCatalog>("POST", "/api/ocr/select", { provider }, undefined, signal);
