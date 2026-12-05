import type { MistakeConfirmation, MistakeItem } from "../types/mistake";
import type { BackgroundJob } from "../types/textbook";
import { apiGet, apiSend, enc, parse, qs } from "./client";
import { currentLearnerId } from "./identity";

function mistakeForm(
  file: File,
  input: { sourceText?: string; originalAnswer?: string; learnerId?: string; autoConfirm?: boolean },
  captureId?: string,
) {
  const body = new FormData();
  body.append("file", file);
  if (captureId !== undefined) body.append("captureId", captureId);
  body.append("sourceText", input.sourceText ?? "");
  body.append("originalAnswer", input.originalAnswer ?? "");
  body.append("learnerId", input.learnerId ?? currentLearnerId());
  if (input.autoConfirm) body.append("autoConfirm", "true");
  return body;
}

export const importMistake = (
  file: File,
  input: { sourceText?: string; originalAnswer?: string; learnerId?: string; autoConfirm?: boolean } = {},
) => fetch("/api/mistakes/import", { method: "POST", body: mistakeForm(file, input) }).then((r) => parse<MistakeItem>(r));

export const queueMistakeImport = (
  file: File,
  captureId: string,
  input: { sourceText?: string; originalAnswer?: string; learnerId?: string; autoConfirm?: boolean } = {},
) => fetch("/api/mistakes/import-jobs", { method: "POST", body: mistakeForm(file, input, captureId) })
  .then((r) => parse<BackgroundJob<MistakeItem> & { captureId: string }>(r));

export const loadMistakeImportJob = (jobId: string) => apiGet<BackgroundJob<MistakeItem>>(`/api/jobs/${enc(jobId)}`);
export const cancelMistakeImportJob = (jobId: string) => apiSend<BackgroundJob<MistakeItem>>("POST", `/api/jobs/${enc(jobId)}/cancel`);
export const retryMistakeImportJob = (jobId: string) => apiSend<BackgroundJob<MistakeItem>>("POST", `/api/jobs/${enc(jobId)}/retry`);
export const loadMistakes = (learnerId: string = currentLearnerId(), signal?: AbortSignal) =>
  apiGet<{ items: MistakeItem[] }>(`/api/mistakes${qs({ learnerId })}`, signal).then((r) => r.items);
export const loadMistake = (mistakeId: string, signal?: AbortSignal) =>
  apiGet<MistakeItem>(`/api/mistakes/${enc(mistakeId)}`, signal);
export const confirmMistake = (mistakeId: string, input: MistakeConfirmation) => apiSend<MistakeItem>("PATCH", `/api/mistakes/${mistakeId}`, input);
export const archiveMistake = async (mistakeId: string): Promise<void> => {
  await apiSend<MistakeItem>("PATCH", `/api/mistakes/${mistakeId}/archive`, { archived: true });
};
