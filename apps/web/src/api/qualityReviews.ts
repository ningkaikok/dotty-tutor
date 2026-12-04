import { apiGet, apiSend, enc, qs } from "./client";

export interface QualityReviewPackage {
  packageId: string; title: string; sourceKind: string; source: Record<string, unknown>;
  createdAt: number; cases?: number; pending?: number; reviewed?: number;
}

export interface QualityReviewCaseSummary {
  caseId: string; externalCaseId: string; packageId: string; ordinal: number; subject: string;
  sourcePage: number; sourceKind: string; sourceFingerprint: string; inputFingerprint: string;
  outputFingerprint: string; recordVersion: number; reviewStatus: string;
  sourceVerification: string; assetVerification: string; counted: boolean;
}

export interface QualityReviewInboxItem extends QualityReviewCaseSummary {
  sourceKey: string; sourceTitle: string; uploadId: string | null; chapterIds: string[];
}

export interface QualityReviewInboxMediaTask {
  mediaId: string; chapterId: string; publicationId: string; lessonId: string; version: number;
  title: string; status: string; sourceKey: string; uploadId: string | null; sourceRevisionId: string;
}

export interface QualityReviewInbox {
  items: QualityReviewInboxItem[]; total: number; pendingCount: number; reviewedCount: number;
  unlinkedCount: number; mediaTasks: QualityReviewInboxMediaTask[];
  coursewareTasks?: Array<{ coursewareId: string; chapterId: string; sourceRevisionId: string; sourceKey: string; uploadId: string | null; title: string; status: string; pageCount: number; pendingPageCount: number }>;
  coursewarePendingCount?: number; mediaPendingCount: number;
}

export interface QualityReviewInboxFilters { chapterId?: string; uploadId?: string; includeReviewed?: boolean; }

export interface QualityReviewDecision {
  reviewId: string; reviewedRecordVersion: number; stage: "provisional" | "final";
  actorId: string; actorKind: string; identityVerified: boolean; displayName: string;
  decision: "accepted" | "rejected" | "needs_changes"; rationale: string;
  verifiedQuote: string; claimedQuote: string; createdAt: number;
}

export interface QualityReviewRevision {
  recordVersion: number; sourceFingerprint: string; inputFingerprint: string; outputFingerprint: string;
  input: Record<string, unknown>; expected: Record<string, unknown>; actual: Record<string, unknown>;
  createdBy: string; createdByIdentityVerified: boolean; createdAt: number;
}

export interface QualityReviewCase extends QualityReviewCaseSummary {
  source: Record<string, unknown>; sourceLocator: Record<string, unknown>;
  input: Record<string, unknown>; expected: Record<string, unknown>; actual: Record<string, unknown>;
  createdBy: string; createdByIdentityVerified: boolean; sourceVerifiedAt: number | null;
  sourceVerifiedHash: string | null; revisions: QualityReviewRevision[]; decisions: QualityReviewDecision[];
}

const isRecord = (v: unknown): v is Record<string, unknown> => Boolean(v) && typeof v === "object" && !Array.isArray(v);
const STRIP_SOURCE_KEYS = ["file", "path", "sourceFilePath", "sourceKind", "counted", "assetVerification"] as const;

export const listQualityReviewPackages = () =>
  apiGet<{ items?: QualityReviewPackage[] }>("/api/quality-reviews/packages").then((p) => (Array.isArray(p.items) ? p.items : []));

export async function listQualityReviewInbox(filters: QualityReviewInboxFilters = {}, signal?: AbortSignal): Promise<QualityReviewInbox> {
  const result = await apiGet<QualityReviewInbox>(`/api/quality-reviews/inbox${qs({
    chapterId: filters.chapterId, uploadId: filters.uploadId, includeReviewed: filters.includeReviewed ? "true" : undefined,
  })}`, signal);
  if (!Array.isArray(result.items) || !Array.isArray(result.mediaTasks)
    || ![result.total, result.pendingCount, result.reviewedCount, result.unlinkedCount, result.mediaPendingCount].every(Number.isFinite)) {
    throw new Error("来源复核列表格式无效，请重试。");
  }
  return result;
}

export const listQualityReviewCases = (packageId: string) =>
  apiGet<{ items?: QualityReviewCaseSummary[] }>(`/api/quality-reviews/packages/${enc(packageId)}/cases`)
    .then((p) => (Array.isArray(p.items) ? p.items : []));

export const getQualityReviewCase = (caseId: string) => apiGet<QualityReviewCase>(`/api/quality-reviews/cases/${enc(caseId)}`);

export async function importQualityReviewManifest(input: unknown): Promise<QualityReviewPackage> {
  if (!isRecord(input) || !Array.isArray(input.cases) || input.cases.length < 1 || input.cases.length > 250) {
    throw new Error("请选择包含来源、原文定位和预期结果的有效 JSON 文件");
  }
  const cases = input.cases.map((c, i) => {
    if (!isRecord(c) || !isRecord(c.source) || !isRecord(c.expected) || !isRecord(c.sourceLocator)) {
      throw new Error(`第 ${i + 1} 个案例缺少来源、定位或预期内容`);
    }
    const source = { ...c.source };
    for (const k of STRIP_SOURCE_KEYS) delete source[k];
    return {
      id: c.id, subject: c.subject, sourcePage: c.sourcePage, source, sourceLocator: c.sourceLocator,
      input: isRecord(c.input) ? c.input : {}, expected: c.expected, actual: isRecord(c.actual) ? c.actual : {},
    };
  });
  return apiSend<QualityReviewPackage>("POST", "/api/quality-reviews/packages", {
    title: typeof input.title === "string" ? input.title : "开放教材质量复核",
    source: { manifestSha256: typeof input.manifestSha256 === "string" ? input.manifestSha256 : "", preparationReport: isRecord(input.report) ? input.report : {} },
    cases,
  });
}

export const recordQualityReviewDecision = (
  caseId: string,
  input: { expectedRecordVersion: number; decision: QualityReviewDecision["decision"]; rationale: string; verifiedQuote: string; displayName: string },
) => apiSend<QualityReviewCase>("POST", `/api/quality-reviews/cases/${enc(caseId)}/decisions`, input);

export const reviseQualityReviewCase = (
  caseId: string,
  input: { expectedRecordVersion: number; input: Record<string, unknown>; expected: Record<string, unknown>; actual: Record<string, unknown> },
) => apiSend<QualityReviewCase>("POST", `/api/quality-reviews/cases/${enc(caseId)}/revisions`, input);
