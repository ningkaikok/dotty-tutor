import { apiSend, enc, parse } from "./client";
import { currentLearnerId } from "./identity";

export type VoiceTranscriptDraft = {
  revision: number; text: string; source: "manual" | "browser_speech_recognition" | "speech_to_text";
  confidence: Record<string, unknown> | null; ambiguityFlags: string[];
  needsConfirmation: boolean; updatedAt: number;
};

export type VoiceTurn = { turnId: string; transcriptRevision: number; transcript: string; response: string; createdAt: number };

export type VoiceSession = {
  sessionId: string; learnerId: string; chapterId: string; publicationId: string; lessonId: string;
  blockId: string; contextLabel: string; generation: number; active: boolean;
  draftTranscript: VoiceTranscriptDraft | null;
  confirmedTranscript: { revision: number; text: string; confirmedAt: number } | null;
  turns: VoiceTurn[];
  transcription: { available: boolean; provider: string | null; detail: string | null };
  recoveryToken?: string; expiresAt: number;
};

export type VoiceResponse = { status: "completed" | "superseded" | "duplicate"; sessionId: string; generation: number; turn: VoiceTurn | null };

export type VoiceSessionScope = { learnerId: string; publicationId: string; blockId: string } & (
  | { sourceKind?: "chapter"; chapterId: string; lessonId: string }
  | { sourceKind: "courseware"; coursewareId: string; pageId: string }
);

export type VoiceSessionCredential = { sessionId: string; recoveryToken: string };

const sessionHeaders = (c: VoiceSessionCredential) => ({ "X-Voice-Session-Token": c.recoveryToken, "X-Learner-ID": currentLearnerId() });
const sessionUrl = (c: VoiceSessionCredential, suffix = "") => `/api/voice/sessions/${enc(c.sessionId)}${suffix}`;

export const createVoiceSession = (scope: VoiceSessionScope) =>
  apiSend<VoiceSession>(
    "POST",
    scope.sourceKind === "courseware" ? `/api/courseware/${enc(scope.coursewareId)}/voice-sessions` : "/api/voice/sessions",
    scope.sourceKind === "courseware"
      ? { learnerId: scope.learnerId, publicationId: scope.publicationId, pageId: scope.pageId, blockId: scope.blockId }
      : { learnerId: scope.learnerId, publicationId: scope.publicationId, chapterId: scope.chapterId, lessonId: scope.lessonId, blockId: scope.blockId },
    { "X-Learner-ID": currentLearnerId() },
  );

export const getVoiceSession = (c: VoiceSessionCredential) =>
  fetch(sessionUrl(c), { headers: sessionHeaders(c), cache: "no-store" }).then((r) => parse<VoiceSession>(r));

export const saveVoiceTranscript = (
  c: VoiceSessionCredential, text: string, source: VoiceTranscriptDraft["source"] = "manual", browserConfidence: number | null = null,
) => apiSend<VoiceSession>("PUT", sessionUrl(c, "/transcript"), { text, source, browserConfidence }, sessionHeaders(c));

export async function transcribeVoiceAudio(
  c: VoiceSessionCredential, audio: Blob, filename: string,
): Promise<{ session: VoiceSession; transcript: { text: string; confidence: Record<string, unknown> | null; ambiguityFlags: string[]; needsConfirmation: true } }> {
  const form = new FormData();
  form.set("audio", audio, filename);
  return parse(await fetch(sessionUrl(c, "/transcribe"), { method: "POST", headers: sessionHeaders(c), body: form }));
}

export const confirmVoiceTranscript = (c: VoiceSessionCredential, revision: number, text: string) =>
  apiSend<VoiceSession>("POST", sessionUrl(c, "/confirm-transcript"), { revision, text }, sessionHeaders(c));

export const requestVoiceResponse = (
  c: VoiceSessionCredential, input: { turnId: string; transcriptRevision: number; expectedGeneration: number }, signal?: AbortSignal,
) => fetch(sessionUrl(c, "/responses"), {
  method: "POST", headers: { ...sessionHeaders(c), "Content-Type": "application/json" }, body: JSON.stringify(input), signal,
}).then((r) => parse<VoiceResponse>(r));

export const cancelVoiceResponse = (c: VoiceSessionCredential, expectedGeneration: number) =>
  apiSend<{ cancelled: boolean; session: VoiceSession }>("POST", sessionUrl(c, "/cancel"), { expectedGeneration }, sessionHeaders(c));
