import type {
  PublicationDetail, PublicationRevisionResult, PublicationStatus,
  PublicationSummary, PublicationWorkspaceState,
} from "../types/publication";
import type { LessonDocument } from "../types/lesson";
import { apiGet, apiSend, enc, GeneratedSuccess } from "./client";

type GeneratedPublicationRevisionResponse = GeneratedSuccess<"create_publication_revision_api_publications__publication_id__revisions_post">;

export const saveLesson = (document: LessonDocument) => apiSend("POST", "/api/lessons", document);

export const createPublication = (input: { title: string; sourceUploadId?: string; lessonIds: string[] }) =>
  apiSend<PublicationSummary>("POST", "/api/publications", input);

export const updatePublicationStatus = (publicationId: string, status: PublicationStatus) =>
  apiSend<PublicationSummary>("PATCH", `/api/publications/${publicationId}/status`, { status });

export const createPublicationRevision = (publicationId: string) =>
  apiSend<PublicationRevisionResult & GeneratedPublicationRevisionResponse>("POST", `/api/publications/${publicationId}/revisions`);

export const loadPublicationWorkspace = (sourceUploadId: string) =>
  apiGet<PublicationWorkspaceState>(`/api/publications/source/${enc(sourceUploadId)}`);

export const loadPublishedPublications = (signal?: AbortSignal) =>
  apiGet<{ items: PublicationSummary[] }>("/api/publications?status=published", signal).then((r) => r.items);

export const loadPublishedPublication = (publicationId: string, signal?: AbortSignal) =>
  apiGet<PublicationDetail>(`/api/publications/${publicationId}`, signal);
