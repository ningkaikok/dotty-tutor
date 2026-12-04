import { apiGet, apiResourceUrl, apiSend, enc, qs } from "./client";

export type LessonMediaScene = {
  sceneId: string; order: number; kind: string; title: string; narration: string;
  sourceRefs: Array<{ sourceRevisionId: string; page: number; sentenceId?: string; quote?: string }>;
};

export type LessonMediaReview = {
  reviewId: string; mediaId: string; mediaVersion: number; artifactSha256: string;
  actor: { actorId: string; actorKind: string; identityVerified: boolean; displayName?: string };
  decision: "approve" | "request_changes" | "publish"; note: string; createdAt: number;
};

export type LessonMedia = {
  mediaId: string; seriesId: string; version: number; chapterId: string; publicationId: string;
  lessonId: string; sourceRevisionId: string; title: string; subject: "math" | "english" | "science";
  license: string; sourceTitle: string | null; sourceUrl: string | null; attributionText: string | null;
  distributionScope: "student" | "local_only"; sourceSnapshot: Record<string, unknown>;
  rendererSnapshot: Record<string, unknown>; scenes: LessonMediaScene[]; status: string;
  durationSeconds: number | null; artifactSha256: string | null;
  consistencyReview: { passed: boolean; issues: Array<{ code: string; message: string }>; checks: Record<string, boolean> } | null;
  reviews: LessonMediaReview[];
  renderJob: { jobId: string; status: string; progress: number; message: string; attemptCount: number; maxAttempts: number; lastError?: string | null } | null;
  createdAt: number; publishedAt: number | null;
};

export type PublishedLessonMedia = {
  mediaId: string; version: number; title: string; subject: "math" | "english" | "science";
  sourceRevisionId: string; sourceTitle: string | null; sourceUrl: string | null;
  attributionText: string | null; durationSeconds: number; videoUrl: string;
  captionsUrl: string; captionsDownloadUrl: string;
};

export const listPublishedLessonMedia = (chapterId: string, publicationId: string, lessonId: string, signal?: AbortSignal) =>
  apiGet<{ chapterId: string; publicationId: string; lessonId: string; sourceRevisionId: string; items: PublishedLessonMedia[] }>(
    `/api/chapters/${enc(chapterId)}/media/published${qs({ publicationId, lessonId })}`, signal,
  );

export const listLessonMedia = (chapterId: string, publicationId: string, lessonId: string, signal?: AbortSignal) =>
  apiGet<{ items?: LessonMedia[] }>(`/api/lesson-media/lessons/${[chapterId, publicationId, lessonId].map(enc).join("/")}`, signal)
    .then((r) => (Array.isArray(r.items) ? r.items : []));

export const createLessonMediaDraft = (input: { chapterId: string; publicationId: string; lessonId: string; sourceRevisionId: string }) =>
  apiSend<LessonMedia>("POST", "/api/lesson-media/drafts", input);

export const createLessonMediaRevision = (mediaId: string, expectedVersion: number, sceneEdits: Array<{ sceneId: string; narration: string }>) =>
  apiSend<LessonMedia>("POST", `/api/lesson-media/${enc(mediaId)}/revisions`, { expectedVersion, sceneEdits });

export const enqueueLessonMediaRender = (mediaId: string, expectedVersion: number) =>
  apiSend<LessonMedia["renderJob"]>("POST", `/api/lesson-media/${enc(mediaId)}/render`, { expectedVersion });

export const cancelLessonMediaRender = async (mediaId: string): Promise<void> => {
  await apiSend("DELETE", `/api/lesson-media/${enc(mediaId)}/render`);
};

export const reviewLessonMedia = (mediaId: string, decision: "approve" | "request_changes", note: string) =>
  apiSend<LessonMedia>("POST", `/api/lesson-media/${enc(mediaId)}/review`, { decision, note });

export const publishLessonMedia = (mediaId: string) =>
  apiSend<LessonMedia>("POST", `/api/lesson-media/${enc(mediaId)}/publish`, {});

export const lessonMediaTeacherAssetUrl = (mediaId: string, kind: "asset" | "captions" | "captions/download") =>
  apiResourceUrl(`/api/lesson-media/${enc(mediaId)}/${kind}`);

export const lessonMediaPublicAssetUrl = (path: string) => apiResourceUrl(path);

export const listCoursewareMedia = (coursewareId: string, publicationId: string, signal?: AbortSignal) =>
  apiGet<{ items: LessonMedia[] }>(`/api/courseware/${enc(coursewareId)}/media${qs({ publicationId })}`, signal).then((r) => r.items);

export const createCoursewareMedia = (coursewareId: string, input: { publicationId: string; sourceRevisionId: string; pageIds: string[] }) =>
  apiSend<LessonMedia>("POST", `/api/courseware/${enc(coursewareId)}/media`, input);

export const listPublishedCoursewareMedia = (coursewareId: string, publicationId: string, signal?: AbortSignal) =>
  apiGet<{ items: PublishedLessonMedia[] }>(`/api/courseware/${enc(coursewareId)}/media/published${qs({ publicationId })}`, signal);
