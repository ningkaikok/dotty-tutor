import { describe, expect, it } from "vitest";
import type { Question, TutorMessage, TutorReply, TutorToolEvent } from "../types/index";
import { buildPaperGuardrailTrace, buildTutorGuardrailTrace } from "./guardrailInspectorView";

function sampleQuestion(): Question {
  return {
    id: "q-1",
    questionType: "numeric",
    chapter: "一元一次方程",
    knowledgePoint: "移项求解",
    questionNumber: "1",
    prompt: "解方程 x + 3 = 8",
    givens: ["x + 3 = 8"],
    options: [],
    contentBlocks: [],
    correctAnswer: "SECRET_ANSWER_5",
    answerSpec: {
      answerType: "numeric",
      expected: "SECRET_ANSWER_5",
      accepted: ["5"],
      tolerance: 0,
      unit: "",
    },
  };
}

describe("guardrailInspectorView", () => {
  it("projects tutoring turn plan, state transition, deterministic verification, and tool audit without leaking answers", () => {
    const message: TutorMessage = {
      messageId: "m-2",
      threadId: "t-1",
      role: "assistant",
      content: "移项后 x = 5，我们来做一道变式题确认掌握。",
      inputMode: "structured",
      assessment: "correct",
      createdAt: 1700000000,
      action: {
        type: "advance_stage",
        previousStage: "explain",
        nextStage: "practice",
        deduplication: { status: "passed", retryCount: 0, fallbackUsed: false },
        tutorTurnPlan: {
          replySource: "model-generated",
          intent: { id: "submit-answer", confidence: 0.94, evidence: ["structured-answer"] },
          teachingAction: "generate-micro-practice",
          misconception: {
            category: "calculation",
            hypothesis: "移项未变号",
            evidence: "x = 11",
            evidenceMatched: true,
            confidence: 0.88,
            needsConfirmation: false,
          },
          evaluationEvidence: {
            strategy: "numeric-tolerance",
            submittedRaw: "5",
            tolerance: 0,
            expectedCount: 1,
            evaluatorVersion: "answer-evaluator-v5",
          },
          audit: {
            assessmentAuthority: "deterministic",
            stageAuthority: "tutor-turn-plan",
            misconceptionConfirmed: true,
            generationTeachingAction: "generate-micro-practice",
            teachingActionAdjusted: false,
            modelMayOverride: false,
          },
        },
      },
    };
    const toolEvents: TutorToolEvent[] = [
      {
        eventId: "ev-1",
        threadId: "t-1",
        toolName: "request_variation",
        policyVersion: "tool-policy-v1",
        decision: "allowed",
        reason: "stage=practice",
        executionStatus: "shadow",
        createdAt: 1700000001,
      },
    ];

    const trace = buildTutorGuardrailTrace({
      message,
      stage: "practice",
      mistakeStatus: "unmastered",
      modelRun: { requestedProvider: "deepseek", provider: "deepseek", model: "deepseek-chat", fallback: false },
      question: sampleQuestion(),
      toolEvents,
    });

    expect(trace.steps).toHaveLength(4);
    expect(trace.steps.map((step) => step.boundary)).toEqual([
      "nondeterministic",
      "deterministic",
      "deterministic",
      "storage",
    ]);
    expect(trace.summaryBadges).toContain("确定性判题");
    expect(trace.summaryBadges).toContain("modelMayOverride=false");
    expect(trace.steps[1].facts.some((fact) => fact.value.includes("explain → practice"))).toBe(true);
    expect(trace.steps[2].facts.some((fact) => fact.value.includes("answer-evaluator-v5"))).toBe(true);
    expect(trace.steps[3].facts.some((fact) => fact.value.includes("须过变式验证"))).toBe(true);
    expect(trace.toolEvents).toHaveLength(1);
    expect(JSON.stringify(trace)).not.toContain("SECRET_ANSWER_5");
  });

  it("projects paper practice reply with deterministic grading and mistake linkage without leaking answers", () => {
    const reply: TutorReply = {
      reply: "再检查一下移项时的符号变化。",
      source: "answer-check",
      nextHintLevel: 1,
      canvasAction: "show-base",
      guideContext: {
        assessment: "incorrect",
        assessmentAuthority: "deterministic",
        evaluationEvidence: {
          strategy: "numeric-tolerance",
          submittedRaw: "11",
          tolerance: 0,
          expectedCount: 1,
          evaluatorVersion: "answer-evaluator-v5",
        },
      },
    };

    const trace = buildPaperGuardrailTrace({
      reply,
      question: sampleQuestion(),
      modelRun: { requestedProvider: "mock", provider: "mock", model: "static-demo", fallback: false },
      lastAssessment: "incorrect",
      mistakeNotice: "已自动加入错题本",
    });

    expect(trace.steps).toHaveLength(4);
    expect(trace.summaryBadges).toContain("确定性判题");
    expect(trace.summaryBadges).toContain("Mastery v2");
    expect(trace.steps[2].statusLabel).toBe("程序已裁决");
    expect(trace.steps[3].facts.some((fact) => fact.value.includes("错题本"))).toBe(true);
    expect(JSON.stringify(trace)).not.toContain("SECRET_ANSWER_5");
  });
});
