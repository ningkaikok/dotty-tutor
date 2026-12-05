import type { QuestionPayload } from "../types/question";
import type {
  BatchProcessResult, BackgroundJob, FullPaperResult, FullPaperSummary, LibraryItem, PdfUploadTask,
  QuestionEditRequest, QuestionEditResult, QuestionRegenerationResult, QuestionReviewItem,
  QuestionRevisionActivateResult, QuestionStageRerunResult, RevisionSummary, TextbookImportResult,
} from "../types/textbook";
import { apiGet, apiSend, enc, GeneratedSuccess, parse, qs } from "./client";

type GeneratedQuestionRepairResponse = GeneratedSuccess<"regenerate_question_api_uploads__upload_id__questions__question_source_key__regenerate_post">;
type GeneratedQuestionEditResponse = GeneratedSuccess<"edit_question_api_uploads__upload_id__questions__question_source_key__patch">;
type GeneratedQuestionRevisionActivateResponse = GeneratedSuccess<"activate_question_revision_api_uploads__upload_id__questions__question_source_key__revisions__revision_id__activate_post">;

export const loadQuestion = () => fetch("/api/question").then((r) => parse<QuestionPayload>(r));

export async function importTextbook(file: File, sourceText = ""): Promise<TextbookImportResult> {
  const body = new FormData();
  body.append("file", file);
  body.append("sourceText", sourceText);
  body.append("autoDetect", "true");
  return parse<TextbookImportResult>(await fetch("/api/textbook/import", { method: "POST", body }));
}

export const initPdfUpload = (file: File, chunkSize: number, sourceText = "") =>
  apiSend<PdfUploadTask>("POST", "/api/uploads/init", {
    filename: file.name, size: file.size, contentType: file.type || "application/pdf",
    chunkSize, totalChunks: Math.ceil(file.size / chunkSize), sourceText,
  });

export const uploadPdfChunk = (uploadId: string, index: number, chunk: Blob) =>
  fetch(`/api/uploads/${uploadId}/chunks/${index}`, {
    method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: chunk,
  }).then((r) => parse<{ index: number; received: number; uploadedCount: number }>(r));

export const loadPdfUploadStatus = (uploadId: string) => apiGet<PdfUploadTask>(`/api/uploads/${uploadId}/status`);
export const completePdfUpload = (uploadId: string) =>
  apiSend<BackgroundJob<TextbookImportResult>>("POST", `/api/uploads/${uploadId}/complete?autoDetect=true`);
export const loadBackgroundJob = <T = unknown>(jobId: string) => apiGet<BackgroundJob<T>>(`/api/jobs/${enc(jobId)}`);
export const cancelBackgroundJob = <T = unknown>(jobId: string) => apiSend<BackgroundJob<T>>("POST", `/api/jobs/${enc(jobId)}/cancel`);
export const retryBackgroundJob = <T = unknown>(jobId: string) => apiSend<BackgroundJob<T>>("POST", `/api/jobs/${enc(jobId)}/retry`);

const TERMINAL_JOB_STATUSES = new Set(["succeeded", "failed", "cancelled"]);

export async function waitForBackgroundJob<T = unknown>(
  jobId: string,
  options: {
    initial?: BackgroundJob<T>;
    onUpdate?: (job: BackgroundJob<T>) => void;
    signal?: AbortSignal;
  } = {},
): Promise<BackgroundJob<T>> {
  const { initial, onUpdate, signal } = options;
  if (initial && TERMINAL_JOB_STATUSES.has(initial.status)) {
    return initial;
  }

  // Prefer server-sent events in browser runtimes; transparently fall back to
  // bounded backoff polling when EventSource is unavailable or drops early.
  if (typeof EventSource !== "undefined" && !signal?.aborted) {
    const streamed = await new Promise<BackgroundJob<T> | null>((resolve) => {
      let settled = false;
      const source = new EventSource(`/api/jobs/${enc(jobId)}/events`);
      const finish = (result: BackgroundJob<T> | null) => {
        if (settled) return;
        settled = true;
        source.close();
        signal?.removeEventListener("abort", onAbort);
        resolve(result);
      };
      const onAbort = () => finish(null);
      signal?.addEventListener("abort", onAbort, { once: true });

      const handleSnapshot = (event: Event, terminal: boolean) => {
        try {
          const parsed = JSON.parse((event as MessageEvent<string>).data) as BackgroundJob<T>;
          onUpdate?.(parsed);
          if (terminal || TERMINAL_JOB_STATUSES.has(parsed.status)) {
            finish(parsed);
          }
        } catch {
          finish(null);
        }
      };
      source.addEventListener("progress", (event) => handleSnapshot(event, false));
      source.addEventListener("complete", (event) => handleSnapshot(event, true));
      source.addEventListener("error", () => finish(null));
    });
    if (streamed) return streamed;
  }

  let job = initial ?? await loadBackgroundJob<T>(jobId);
  let delayMs = 400;
  while (job.status === "queued" || job.status === "running") {
    if (signal?.aborted) break;
    await new Promise((resolve) => window.setTimeout(resolve, delayMs));
    delayMs = Math.min(1500, Math.round(delayMs * 1.5));
    job = await loadBackgroundJob<T>(jobId);
    onUpdate?.(job);
  }
  return job;
}

export async function processPdfBatch(uploadId: string, batchId: string, force = false, refreshOcr = false): Promise<BatchProcessResult> {
  const initial = await apiSend<BackgroundJob<BatchProcessResult>>(
    "POST", `/api/uploads/${uploadId}/batches/${batchId}/process${qs({ force, refreshOcr })}`,
  );
  const job = await waitForBackgroundJob<BatchProcessResult>(initial.jobId, { initial });
  if (job.status !== "succeeded" || !job.result) throw new Error(job.lastError?.message || job.message || "批次处理失败");
  return job.result;
}

export const generateFullPaper = (uploadId: string) =>
  apiSend<BackgroundJob<FullPaperResult>>("POST", `/api/uploads/${enc(uploadId)}/full-paper`);

export const loadFullPaperSummary = (uploadId: string) =>
  apiGet<{ uploadId: string; job: BackgroundJob<FullPaperResult> | null; summary: FullPaperSummary; questionPayloads: QuestionPayload[] }>(
    `/api/uploads/${enc(uploadId)}/full-paper/summary`,
  );

const qUrl = (uploadId: string, key: string, suffix = "") => `/api/uploads/${enc(uploadId)}/questions/${enc(key)}${suffix}`;

export const regenerateQuestion = (uploadId: string, key: string, refreshOcr = false) =>
  apiSend<QuestionRegenerationResult & GeneratedQuestionRepairResponse>("POST", qUrl(uploadId, key, `/regenerate${qs({ refreshOcr })}`));

export const loadReviewQueue = (uploadId: string) =>
  apiGet<{ uploadId: string; items: QuestionReviewItem[] }>(`/api/uploads/${enc(uploadId)}/review-queue`);

export const rerunQuestionStage = (uploadId: string, key: string, stage: "extraction" | "solution" | "verification" | "tutor-script") =>
  apiSend<QuestionStageRerunResult>("POST", qUrl(uploadId, key, `/stages/${enc(stage)}/rerun`));

export const loadQuestionReview = (uploadId: string, key: string) =>
  apiGet<QuestionReviewItem>(`/api/uploads/${enc(uploadId)}/review-queue/${enc(key)}`);

export const editQuestion = (uploadId: string, key: string, patch: QuestionEditRequest) =>
  apiSend<QuestionEditResult & GeneratedQuestionEditResponse>("PATCH", qUrl(uploadId, key), patch);

export const listQuestionRevisions = (uploadId: string, key: string) =>
  apiGet<RevisionSummary[]>(qUrl(uploadId, key, "/revisions"));

export const activateQuestionRevision = (uploadId: string, key: string, revisionId: string) =>
  apiSend<QuestionRevisionActivateResult & GeneratedQuestionRevisionActivateResponse>(
    "POST", qUrl(uploadId, key, `/revisions/${enc(revisionId)}/activate`),
  );

export const loadLibrary = () => apiGet<{ items: LibraryItem[] }>("/api/library").then((r) => r.items);
export const loadLibraryItem = (uploadId: string) => apiGet<TextbookImportResult>(`/api/library/${uploadId}`);
export const deleteLibraryItem = async (uploadId: string): Promise<void> => {
  await apiSend<{ status: string }>("DELETE", `/api/library/${uploadId}`);
};
