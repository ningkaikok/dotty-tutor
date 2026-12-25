import type { TutorCanvasState, TutorFormulaRecognition, TutorInput, TutorReply, TutorThread, TutorToolEvent, TutorTurnResult } from "../types/tutoring";
import { apiGet, apiSend, enc, parse, qs } from "./client";
import { currentLearnerId } from "./identity";

export const createTutorThread = (mistakeId: string, learnerId: string = currentLearnerId()) =>
  apiSend<TutorThread>("POST", `/api/mistakes/${mistakeId}/thread${qs({ learnerId })}`);

export const loadTutorThread = (threadId: string) => apiGet<TutorThread>(`/api/tutor/threads/${threadId}`);

export const loadTutorToolEvents = (threadId: string) =>
  apiGet<TutorToolEvent[]>(`/api/tutor/threads/${enc(threadId)}/tool-events`);

export const sendTutorMessage = (
  threadId: string,
  input: {
    content: string; mode: "answer" | "help"; hintLevel: number;
    interactionResult?: Record<string, unknown>; inputId?: string;
    formulaRecognitions?: TutorFormulaRecognition[]; canvasState?: TutorCanvasState;
  },
  idempotencyKey?: string,
) => apiSend<TutorTurnResult>(
  "POST", `/api/tutor/threads/${threadId}/messages`, input, idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined,
);

export async function createTutorInput(
  threadId: string,
  input: {
    content: string; mode: "text" | "structured"; interactionResult: Record<string, unknown>;
    formulaRecognitions?: TutorFormulaRecognition[]; canvasState?: TutorCanvasState;
    photo?: File; questionImage?: File;
  },
): Promise<TutorInput> {
  const form = new FormData();
  form.set("content", input.content);
  form.set("mode", input.mode);
  form.set("interactionResult", JSON.stringify(input.interactionResult));
  form.set("formulaRecognitions", JSON.stringify(input.formulaRecognitions ?? []));
  if (input.canvasState) form.set("canvasState", JSON.stringify(input.canvasState));
  if (input.photo) form.set("photo", input.photo);
  if (input.questionImage) form.set("questionImage", input.questionImage);
  return parse<TutorInput>(await fetch(`/api/tutor/threads/${enc(threadId)}/inputs`, { method: "POST", body: form }));
}

export const decideTutorObservation = (
  inputId: string, decision: { decision: "confirm" | "correct" | "reject"; correctedText?: string },
) => apiSend<TutorInput>("PATCH", `/api/tutor/inputs/${inputId}/observations`, decision);

export const requestHelp = (input: {
  questionId: string; publicationId?: string; studentInput: string; hintLevel: number;
  mode: "answer" | "help"; interactionResult?: Record<string, unknown>;
}) => apiSend<TutorReply>("POST", "/api/help", { ...input, language: "zh" });
