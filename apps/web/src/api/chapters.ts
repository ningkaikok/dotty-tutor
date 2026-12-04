import { apiGet, apiSend, enc, qs, type JsonRequest, type JsonResponse } from "./client";
import { currentLearnerId } from "./identity";
import type { components } from "../types/generated/api";
import type { CanvasAction, QuestionType } from "../types/question";
import type { LessonBlock, LessonSourceRef } from "../types/lesson";
import type { BackgroundJob } from "../types/textbook";
import type {
  ChapterAttemptInput, ChapterAttemptResult, ChapterAttemptReviewInput, ChapterAuthorQuestion,
  ChapterEvidenceOption, ChapterLessonEditInput, ChapterManagement,
  ChapterSource, ChapterSubject, ChapterSummary, PublishedChapter,
} from "../types/chapter";

type CreateRequest = JsonRequest<"create_chapter_api_chapters_post">;
type RevisionRequest = JsonRequest<"revise_chapter_api_chapters__chapter_id__revisions_post">;
type EditRequest = JsonRequest<"edit_lesson_api_chapters__chapter_id__lessons__lesson_id__put">;
type LessonReviewRequest = JsonRequest<"review_lesson_api_chapters__chapter_id__lessons__lesson_id__review_patch">;
type AttemptRequest = JsonRequest<"record_chapter_attempt_api_chapters__chapter_id__attempts_post">;
type ApiManagement = components["schemas"]["ChapterResponse"];
type ApiPublicChapter = components["schemas"]["ChapterPublishedResponse"];
type ApiAttempt = components["schemas"]["ChapterAttemptResponse"];
type ApiChapterPageWithPreview = components["schemas"]["ChapterPage"] & { previewUrl?: unknown };

const QUESTION_TYPES: readonly QuestionType[] = ["choice", "multi-select", "true-false", "short-answer", "fill-blank", "numeric", "draw-line"];
const CANVAS_ACTIONS: readonly CanvasAction[] = ["show-base", "show-point-p", "show-triangles", "show-bisector"];
const CHAPTER_STATUSES = ["draft", "needs_review", "in_review", "published"] as const;
const LESSON_STATUSES = ["draft", "in_review", "approved", "needs_review", "published"] as const;
const QUESTION_KINDS = ["word_meaning", "reference", "explicit", "inference", "short_answer"] as const;

const isRecord = (v: unknown): v is Record<string, unknown> => Boolean(v) && typeof v === "object" && !Array.isArray(v);
const reqStr = (v: unknown, desc: string): string => {
  if (typeof v !== "string" || !v.trim()) throw new Error(`章节服务返回了无效的${desc}`);
  return v;
};
const optStr = (v: unknown) => (typeof v === "string" ? v : undefined);

function pickEvidence(ref: { sourceRevisionId: string; page: number; regionId?: unknown; sentenceId?: unknown; quote?: unknown }): LessonSourceRef {
  return {
    sourceRevisionId: ref.sourceRevisionId,
    page: ref.page,
    ...(typeof ref.regionId === "string" && ref.regionId ? { regionId: ref.regionId } : {}),
    ...(typeof ref.sentenceId === "string" && ref.sentenceId ? { sentenceId: ref.sentenceId } : {}),
    ...(typeof ref.quote === "string" && ref.quote ? { quote: ref.quote } : {}),
  };
}

function evidenceRefFromJson(v: unknown): LessonSourceRef {
  if (!isRecord(v) || typeof v.sourceRevisionId !== "string" || typeof v.page !== "number") {
    throw new Error("章节服务返回了无效的原文依据");
  }
  return pickEvidence({ sourceRevisionId: v.sourceRevisionId, page: v.page, regionId: v.regionId, sentenceId: v.sentenceId, quote: v.quote });
}

function sourceRefsFromPayload(payload: Record<string, unknown>): { sourceRefs?: LessonSourceRef[] } {
  if (!Array.isArray(payload.sourceRefs)) return {};
  const sourceRefs = payload.sourceRefs.flatMap((item) => {
    try { return [evidenceRefFromJson(item)]; } catch { return []; }
  });
  return sourceRefs.length ? { sourceRefs } : {};
}

function normalizeLessonBlocks(blocks: components["schemas"]["LessonBlock"][]): LessonBlock[] {
  return blocks.map((block) => {
    const id = reqStr(block.id, "课程步骤编号");
    const title = reqStr(block.title, "课程步骤标题");
    const p = isRecord(block.payload) ? block.payload : {};
    const field = (name: string) => reqStr(p[name], `课程步骤${name}`);
    const refs = sourceRefsFromPayload(p);
    switch (block.type) {
      case "markdown": return { id, title, type: "markdown", payload: { markdown: field("markdown"), ...refs } };
      case "formula": return { id, title, type: "formula", payload: { latex: field("latex"), ...refs } };
      case "annotation": return { id, title, type: "annotation", payload: { text: field("text"), ...refs } };
      case "quiz": return { id, title, type: "quiz", payload: { questionId: field("questionId"), ...refs } };
      case "hint":
        if (typeof p.level !== "number") throw new Error("章节服务返回了无效的提示级别");
        return { id, title, type: "hint", payload: { level: p.level, hint: field("hint"), ...(optStr(p.question) !== undefined ? { question: p.question as string } : {}), ...refs } };
      case "animation":
        return { id, title, type: "animation", payload: { src: field("src"), ...(optStr(p.poster) !== undefined ? { poster: p.poster as string } : {}), ...(optStr(p.caption) !== undefined ? { caption: p.caption as string } : {}), ...refs } };
      case "diagram": {
        const action = CANVAS_ACTIONS.find((a) => a === p.action);
        if (!action) throw new Error("章节服务返回了不支持的图形操作");
        return { id, title, type: "diagram", payload: { renderer: "geometry", action, text: field("text"), speechText: optStr(p.speechText) ?? field("text"), ...refs } };
      }
    }
  });
}

function questionTypeFields(q: components["schemas"]["ChapterAuthorQuestion"] | components["schemas"]["ChapterPublicQuestion"]) {
  const questionType = QUESTION_TYPES.find((t) => t === q.questionType);
  if (!questionType) throw new Error("章节服务返回了不支持的题型");
  return {
    id: reqStr(q.id, "题目编号"),
    prompt: reqStr(q.prompt, "题目内容"),
    questionType,
    ...(typeof q.knowledgePoint === "string" ? { knowledgePoint: q.knowledgePoint } : {}),
  };
}

function normalizeManagement(res: ApiManagement): ChapterManagement {
  const chapterStatus = CHAPTER_STATUSES.find((s) => s === res.status);
  if (!chapterStatus) throw new Error("章节服务返回了未知章节状态");
  const lessons = res.lessons.map((lesson) => {
    if (!lesson.sourceRevisionId || !lesson.sourceLocator) throw new Error("章节课程缺少来源页定位，无法进入复核");
    const lessonStatus = LESSON_STATUSES.find((s) => s === lesson.status);
    if (!lessonStatus) throw new Error("章节服务返回了未知课程状态");
    const base = {
      lessonId: lesson.lessonId, title: lesson.title, version: lesson.version, status: lessonStatus,
      blocks: normalizeLessonBlocks(lesson.blocks), sourceRevisionId: lesson.sourceRevisionId,
      sourceLocator: { ...lesson.sourceLocator, regions: lesson.sourceLocator.regions ?? [] },
      reviewIssues: lesson.reviewIssues ?? [],
    };
    const q = lesson.questionPayload.question;
    if (!q) {
      if (res.teachingMode !== "tutorial") throw new Error("练习课程缺少检查题");
      return { ...base, knowledgePoints: lesson.knowledgePoints ?? [], evidenceOptions: lesson.evidenceOptions ?? [] };
    }
    const qRev = q as typeof q & { teacherVariants?: string[]; variantReviewStatus?: string };
    const qKind = QUESTION_KINDS.find((k) => k === q.questionKind);
    const answerMode: ChapterAuthorQuestion["answerMode"] = q.answerMode === "objective" || q.answerMode === "short_answer" ? q.answerMode : undefined;
    const authorQuestion: ChapterAuthorQuestion = {
      ...questionTypeFields(q), subject: res.subject,
      ...(Array.isArray(q.correctAnswers) ? { correctAnswers: q.correctAnswers } : {}),
      ...(typeof q.answerSpec?.expected === "string" ? { answerSpec: { expected: q.answerSpec.expected } } : {}),
      ...(qKind ? { questionKind: qKind } : {}),
      ...(answerMode ? { answerMode } : {}),
      ...(Array.isArray(q.acceptedAnswers) ? { acceptedAnswers: q.acceptedAnswers } : {}),
      ...(Array.isArray(qRev.teacherVariants) ? { teacherVariants: qRev.teacherVariants } : {}),
      ...(typeof qRev.variantReviewStatus === "string" ? { variantReviewStatus: qRev.variantReviewStatus } : {}),
      ...(Array.isArray(q.requiredEvidenceRefs) ? { requiredEvidenceRefs: q.requiredEvidenceRefs } : {}),
      ...(isRecord(q.rubric) ? { rubric: q.rubric } : {}),
    };
    const evidenceOptions: ChapterEvidenceOption[] = lesson.evidenceOptions?.map((o) => ({
      ...pickEvidence({ sourceRevisionId: reqStr(o.sourceRevisionId, "候选依据来源修订编号"), page: o.page, regionId: o.regionId, sentenceId: o.sentenceId, quote: o.quote }),
      label: reqStr(o.label, "候选依据说明"),
    })) ?? q.requiredEvidenceRefs?.map((r) => ({
      ...pickEvidence({ ...r, sourceRevisionId: reqStr(r.sourceRevisionId, "依据来源修订编号") }),
      label: r.quote || `第 ${r.page} 页原文区域`,
    })) ?? [];
    return {
      ...base,
      knowledgePoints: lesson.knowledgePoints ?? (q.knowledgePoint ? [q.knowledgePoint] : []),
      questionPayload: { question: authorQuestion },
      evidenceOptions,
    };
  });
  const genJobId = (res as ApiManagement & { generationJobId?: unknown }).generationJobId;
  return {
    chapterId: res.chapterId, subject: res.subject, teachingMode: res.teachingMode ?? "practice",
    title: res.title, status: chapterStatus, version: res.version, recordVersion: res.recordVersion,
    sourceRevisions: res.sourceRevisions.map((rev) => ({
      ...rev,
      pages: rev.pages.map((page) => {
        const previewUrl = (page as ApiChapterPageWithPreview).previewUrl;
        return { ...page, previewUrl: typeof previewUrl === "string" && previewUrl.startsWith("/api/chapters/") ? previewUrl : null };
      }),
    })),
    lessons, currentLessonIds: res.currentLessonIds, reviewIssues: res.reviewIssues,
    publicationId: res.publicationId ?? null, publications: res.publications,
    generationJobId: typeof genJobId === "string" ? genJobId : null,
  };
}

function normalizePublishedChapter(res: ApiPublicChapter): PublishedChapter {
  if (res.status !== "published") throw new Error("学生端只能打开已发布课程");
  return {
    chapterId: res.chapterId, subject: res.subject, teachingMode: res.teachingMode ?? "practice",
    title: res.title, publicationId: res.publicationId, version: res.version, status: "published",
    lessons: res.lessons.map((lesson) => {
      if (!lesson.sourceRevisionId || !lesson.sourceLocator) throw new Error("已发布课程缺少来源页定位");
      const q = lesson.questionPayload.question;
      return {
        lessonId: lesson.lessonId, title: lesson.title, version: lesson.version, status: "published" as const,
        knowledgePoints: lesson.knowledgePoints, blocks: normalizeLessonBlocks(lesson.blocks),
        sourceRevisionId: lesson.sourceRevisionId, sourceLocator: { ...lesson.sourceLocator, regions: lesson.sourceLocator.regions ?? [] },
        evidenceOptions: lesson.evidenceOptions ?? [], reviewIssues: [],
        ...(q ? { questionPayload: { question: questionTypeFields(q) } } : {}),
      };
    }),
  };
}

function normalizeAttempt(res: ApiAttempt): ChapterAttemptResult {
  if (!isRecord(res.feedback) || typeof res.feedback.message !== "string") throw new Error("章节服务返回了无效的作答反馈");
  const reviews = (res.reviews ?? []).flatMap((r) => {
    if (!isRecord(r) || typeof r.reviewer !== "string" || (r.decision !== "correct" && r.decision !== "incorrect") || typeof r.note !== "string") return [];
    return [{ reviewer: r.reviewer, decision: r.decision as "correct" | "incorrect", note: r.note, ...(typeof r.createdAt === "number" ? { createdAt: r.createdAt } : {}) }];
  });
  return {
    attemptId: res.attemptId, publicationId: res.publicationId, lessonId: res.lessonId, learnerId: res.learnerId,
    answer: res.answer ?? {}, evidenceRefs: (res.evidenceRefs ?? []).map(evidenceRefFromJson),
    assessment: res.assessment, evidenceVerdict: res.evidenceVerdict,
    feedback: { message: res.feedback.message, ...(isRecord(res.feedback.evidence) ? { evidence: res.feedback.evidence } : {}) },
    reviews,
  };
}

export const listChapters = (): Promise<ChapterSummary[]> =>
  apiGet<JsonResponse<"list_chapters_api_chapters_get", 200>>("/api/chapters").then((r) => r.items);

export const createChapter = (request: { subject: ChapterSubject; title: string; source: ChapterSource }) =>
  apiSend<JsonResponse<"create_chapter_api_chapters_post", 201>>("POST", "/api/chapters", { ...request, teachingMode: "practice" } satisfies CreateRequest).then(normalizeManagement);

export const loadChapter = (chapterId: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_chapter_api_chapters__chapter_id__get", 200>>(`/api/chapters/${enc(chapterId)}`, signal).then(normalizeManagement);

export const reviseChapter = (chapterId: string, source: ChapterSource, expectedRecordVersion: number) =>
  apiSend<JsonResponse<"revise_chapter_api_chapters__chapter_id__revisions_post", 200>>("POST", `/api/chapters/${enc(chapterId)}/revisions`, { source, expectedRecordVersion } satisfies RevisionRequest).then(normalizeManagement);

export const generateChapter = (chapterId: string) =>
  apiSend<JsonResponse<"generate_chapter_api_chapters__chapter_id__generate_post", 200>>("POST", `/api/chapters/${enc(chapterId)}/generate`).then(normalizeManagement);

export const generateChapterAi = (chapterId: string, expectedRecordVersion: number) =>
  apiSend<BackgroundJob>("POST", `/api/chapters/${enc(chapterId)}/generate-ai`, { expectedRecordVersion });

export const loadChapterAiJob = (jobId: string) => apiGet<BackgroundJob>(`/api/jobs/${enc(jobId)}`);
export const retryChapterAiJob = (jobId: string) => apiSend<BackgroundJob>("POST", `/api/jobs/${enc(jobId)}/retry`);
export const cancelChapterAiJob = (jobId: string) => apiSend<BackgroundJob>("POST", `/api/jobs/${enc(jobId)}/cancel`);

export const editChapterLesson = (chapterId: string, lessonId: string, request: ChapterLessonEditInput, expectedRecordVersion: number) =>
  apiSend<JsonResponse<"edit_lesson_api_chapters__chapter_id__lessons__lesson_id__put", 200>>(
    "PUT", `/api/chapters/${enc(chapterId)}/lessons/${enc(lessonId)}`, { ...request, expectedRecordVersion } satisfies EditRequest,
  ).then(normalizeManagement);

export const reviewChapterLesson = (chapterId: string, lessonId: string, request: Omit<LessonReviewRequest, "expectedRecordVersion">, expectedRecordVersion: number) =>
  apiSend<JsonResponse<"review_lesson_api_chapters__chapter_id__lessons__lesson_id__review_patch", 200>>(
    "PATCH", `/api/chapters/${enc(chapterId)}/lessons/${enc(lessonId)}/review`, { ...request, expectedRecordVersion } satisfies LessonReviewRequest,
  ).then(normalizeManagement);

export const publishChapter = (chapterId: string) =>
  apiSend<JsonResponse<"publish_chapter_api_chapters__chapter_id__publish_post", 201>>("POST", `/api/chapters/${enc(chapterId)}/publish`);

export const loadPublishedChapter = (chapterId: string, publicationId?: string, signal?: AbortSignal) =>
  apiGet<JsonResponse<"get_published_chapter_api_chapters__chapter_id__published_get", 200>>(
    `/api/chapters/${enc(chapterId)}/published${qs({ publicationId })}`, signal,
  ).then(normalizePublishedChapter);

export const submitChapterAttempt = (chapterId: string, request: ChapterAttemptInput) => {
  const body: AttemptRequest = {
    attemptId: request.attemptId, lessonId: request.lessonId, questionId: request.questionId,
    learnerId: request.learnerId || currentLearnerId(), publicationId: request.publicationId,
    answer: request.answer, evidenceRefs: request.evidenceRefs.map((r) => ({ ...pickEvidence(r) })),
  };
  return apiSend<JsonResponse<"record_chapter_attempt_api_chapters__chapter_id__attempts_post", 200>>(
    "POST", `/api/chapters/${enc(chapterId)}/attempts`, body,
  ).then(normalizeAttempt);
};

export const loadChapterAttempt = (chapterId: string, attemptId: string) =>
  apiGet<JsonResponse<"get_chapter_attempt_api_chapters__chapter_id__attempts__attempt_id__get", 200>>(
    `/api/chapters/${enc(chapterId)}/attempts/${enc(attemptId)}`,
  ).then(normalizeAttempt);

export const loadChapterAttemptForReview = (chapterId: string, attemptId: string) =>
  apiGet<JsonResponse<"get_chapter_attempt_for_review_api_chapters__chapter_id__review_attempts__attempt_id__get", 200>>(
    `/api/chapters/${enc(chapterId)}/review-attempts/${enc(attemptId)}`,
  ).then(normalizeAttempt);

export const reviewChapterAttempt = (chapterId: string, attemptId: string, request: ChapterAttemptReviewInput) =>
  apiSend<JsonResponse<"review_chapter_attempt_api_chapters__chapter_id__attempts__attempt_id__review_patch", 200>>(
    "PATCH", `/api/chapters/${enc(chapterId)}/attempts/${enc(attemptId)}/review`, request,
  ).then(normalizeAttempt);

export const deleteChapter = async (chapterId: string): Promise<void> => {
  await apiSend("DELETE", `/api/chapters/${enc(chapterId)}`);
};
