import { apiGet, DEMO_LEARNER_ID, qs, type GeneratedSuccess } from "./client";

type MetricsResponse = GeneratedSuccess<"get_model_call_metrics_api_metrics_model_calls_get">;
type LearningCostReportResponse = GeneratedSuccess<"get_learning_cost_report_api_reports_learning_cost_get">;

export interface ModelCallMetricRow {
  runtime: string; task: string; provider: string; model: string;
  calls: number; failures: number; avgDurationMs: number; totalOutputTokens: number;
}

export interface ModelCallMetricsSnapshot { days: number; items: ModelCallMetricRow[]; }

export interface ModelCallMetricsSummary {
  logicalCalls: number; failures: number; failureRate: number | null; avgDurationMs: number | null;
  totalPromptTokens: number | null; totalOutputTokens: number | null;
  tokenMeasuredCalls: number; tokenCoverageRate: number | null;
}

export interface LearningFunnelSnapshot {
  learnerId: string;
  mistakes: { imported: number; confirmed: number; confirmationRate: number | null };
  tutoring: { confirmedMistakes: number; threadsStarted: number };
  verification: { answeredVariations: number; correctVariations: number; passRate: number | null };
  review: { scheduledTasks: number; completedTasks: number; completionRate: number | null };
  learningEffect: {
    sameKnowledgePointReerrorCount: number;
    sameKnowledgePointReerrorDenominator: number;
    sameKnowledgePointReerrorRate: number | null;
  };
}

export interface LearningCostReport {
  learnerId: string; days: number; generatedAt: number;
  scope: { learning: "learner_cumulative"; modelCalls: "global_rolling_window"; costUnit: "proxy_only" };
  learning: LearningFunnelSnapshot;
  modelCost: { summary: ModelCallMetricsSummary; items: ModelCallMetricRow[] };
  limitations: string[];
}

export async function loadModelCallMetrics(days = 7): Promise<ModelCallMetricsSnapshot> {
  const payload = await apiGet<MetricsResponse>(`/api/metrics/model-calls${qs({ days })}`);
  return {
    days: typeof payload.days === "number" ? payload.days : 7,
    items: (Array.isArray(payload.items) ? payload.items : []) as ModelCallMetricRow[],
  };
}

export async function loadLearningCostReport(days = 7, learnerId = DEMO_LEARNER_ID): Promise<LearningCostReport> {
  const payload = await apiGet<LearningCostReportResponse>(`/api/reports/learning-cost${qs({ learnerId, days })}`);
  return payload as unknown as LearningCostReport;
}
