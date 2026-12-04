import { apiGet, apiSend, enc } from "./client";

export type QualityReviewModel = { provider: string; label: string; available: boolean; models: string[]; detail: string };

export type QualityReviewArm = {
  arm: "A" | "B"; status: "pending" | "running" | "succeeded" | "failed" | "cancelled";
  output: Record<string, unknown> | null; durationMs: number | null; promptTokens: number | null;
  outputTokens: number | null; cost: number | null; error: { message: string } | null;
  actualProvider?: string | null; actualModel?: string | null;
};

export type QualityReviewRunCase = {
  caseId: string; ordinal: number; recordVersion: number; sourceKind: string;
  sourceFingerprint: string; inputFingerprint: string; outputFingerprint: string;
  snapshot: {
    source: Record<string, unknown>; sourceLocator: Record<string, unknown>; sourcePage: number | null;
    input: Record<string, unknown>; expected: Record<string, unknown>; actual: Record<string, unknown>;
  };
  arms: Partial<Record<"A" | "B", QualityReviewArm>>;
};

export type QualityReviewRating = {
  caseId: string; actorId: string; actorKind: string; identityVerified: boolean;
  aPass: boolean; bPass: boolean; preferred: "A" | "B" | "tie" | "neither"; rationale: string;
};

export type QualityReviewRun = {
  runId: string; taskInstruction: string; status: "queued" | "running" | "completed" | "failed" | "cancelled";
  cancelRequested: boolean; perCallTimeoutSeconds: number; totalBudgetSeconds: number; maxOutputTokens: number;
  error: { message: string } | null; cases: QualityReviewRunCase[]; ratings: QualityReviewRating[];
  blind: boolean; models: { baseline: { provider: string; model: string }; candidate: { provider: string; model: string } } | null;
};

export type QualityReviewRunCreate = {
  caseIds: string[]; taskInstruction: string;
  baseline: { provider: string; model: string }; candidate: { provider: string; model: string };
  perCallTimeoutSeconds: number; totalBudgetSeconds: number; maxOutputTokens: number;
};

export const listQualityReviewRunModels = () =>
  apiGet<{ providers?: QualityReviewModel[] }>("/api/quality-review-runs/models").then((p) => (Array.isArray(p.providers) ? p.providers : []));

export const listQualityReviewRuns = () =>
  apiGet<{ items?: QualityReviewRun[] }>("/api/quality-review-runs").then((p) => (Array.isArray(p.items) ? p.items : []));

export const getQualityReviewRun = (runId: string) => apiGet<QualityReviewRun>(`/api/quality-review-runs/${enc(runId)}`);
export const createQualityReviewRun = (input: QualityReviewRunCreate) => apiSend<QualityReviewRun>("POST", "/api/quality-review-runs", input);
export const cancelQualityReviewRun = (runId: string) =>
  apiSend<{ run: QualityReviewRun }>("POST", `/api/quality-review-runs/${enc(runId)}/cancel`).then((p) => p.run);

export const rateQualityReviewCase = (
  runId: string,
  input: { caseId: string; aPass: boolean; bPass: boolean; preferred: QualityReviewRating["preferred"]; rationale: string },
) => apiSend<QualityReviewRun>("POST", `/api/quality-review-runs/${enc(runId)}/ratings`, input);

export const getQualityReviewRunStatistics = (runId: string) =>
  apiGet<Record<string, unknown>>(`/api/quality-review-runs/${enc(runId)}/summary`);

export const getQualityReviewGoldExport = () => apiGet<Record<string, unknown>>("/api/quality-review-runs/gold-export");
