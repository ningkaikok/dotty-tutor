import { useEffect, useRef, useState } from "react";
import { Button, Notice, Skeleton } from "../../../components/ui";
import { confirmMistake } from "../../../api/mistakes";
import { loadTutorToolEvents } from "../../../api/tutoring";
import { QuestionAnswer } from "../../../components/QuestionAnswer";
import { RichText } from "../../../RichText";
import { displayedPrompt } from "../../../questionPresentation";
import type { MistakeErrorReason, MistakeItem, TutorStage, TutorToolEvent } from "../../../types/index";
import type { TutorCanvasState } from "../../../types/tutoring";
import { EvaluationEvidence } from "../../../components/EvaluationEvidence";
import { GuardrailInspector } from "../../../components/GuardrailInspector";
import { buildTutorGuardrailTrace } from "../../../components/guardrailInspectorView";
import { resolveMistakeAttribution } from "../attribution";
import { useMistakeTutor } from "../useMistakeTutor";
import { ERROR_REASONS } from "../errorReasons";
import { MistakeAttribution } from "./MistakeAttribution";
import { VariationPractice } from "./VariationPractice";
import { TutorInputComposer } from "./TutorInputComposer";
import { TutorObservationReview } from "./TutorObservationReview";
import { useTutorInput } from "../useTutorInput";
import { buildStructuredAnswer } from "../structuredAnswer";

interface MistakeTutorProps {
  item: MistakeItem;
  autoContinue?: boolean;
  onMastered?: () => void;
}

const STAGES: Array<{ id: "understanding" | "practice" | "verify"; label: string }> = [
  { id: "understanding", label: "理解错因" },
  { id: "practice", label: "巩固练习" },
  { id: "verify", label: "掌握验证" },
];

function visibleStage(stage: TutorStage): (typeof STAGES)[number]["id"] {
  return stage === "diagnose" || stage === "explain" ? "understanding" : stage;
}

function assessmentLabel(message: { assessment?: string; action: Record<string, unknown> }) {
  if (message.assessment === "incorrect") return "需要修正";
  if (message.assessment !== "correct") return "继续思考";
  const plan = message.action.tutorTurnPlan as { audit?: { assessmentAuthority?: string } } | undefined;
  return plan?.audit?.assessmentAuthority === "deterministic" ? "答案正确" : "理解方向正确";
}

function messageEvidence(action: Record<string, unknown>): Record<string, unknown> | undefined {
  const plan = action.tutorTurnPlan;
  if (typeof plan !== "object" || plan === null || Array.isArray(plan)) return undefined;
  const evidence = (plan as Record<string, unknown>).evaluationEvidence;
  return typeof evidence === "object" && evidence !== null && !Array.isArray(evidence)
    ? evidence as Record<string, unknown>
    : undefined;
}

export function MistakeTutor({ item, autoContinue = false, onMastered }: MistakeTutorProps) {
  const state = useMistakeTutor(item);
  const inputState = useTutorInput(state.thread?.threadId ?? "");
  const messagesEnd = useRef<HTMLDivElement>(null);

  // 只有错题确认时没有留下错因，才需要在陪练首轮补一次自评；已经有值时
  // 这个步骤完全不出现，行为和迁移前一致。跳过时保持 resolved=true 但不
  // 写回任何值——“跳过”和“unknown（完全不会）”是两种不同的学生状态，
  // 混在一起会污染后续出题策略。
  const [assessmentResolved, setAssessmentResolved] = useState(Boolean(item.errorReason));
  const [selectedReason, setSelectedReason] = useState<MistakeErrorReason | "">("");
  const [savingReason, setSavingReason] = useState(false);
  const [reasonError, setReasonError] = useState("");
  const [canvasState, setCanvasState] = useState<TutorCanvasState | null>(null);
  const [toolEvents, setToolEvents] = useState<TutorToolEvent[]>([]);
  const [loadingTools, setLoadingTools] = useState(false);
  const loadedToolsKey = useRef("");

  useEffect(() => {
    messagesEnd.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [state.thread?.messageCount]);

  useEffect(() => {
    setToolEvents([]);
    loadedToolsKey.current = "";
  }, [state.thread?.threadId]);

  if (state.loading) return <Skeleton label="正在恢复这道题的辅导上下文…" />;
  if (!state.thread) return <Notice tone="danger">{state.error || "无法创建辅导记录"}</Notice>;

  const thread = state.thread;
  const question = item.questionPayload.question;
  const activeStage = STAGES.findIndex((stage) => stage.id === visibleStage(thread.stage));
  const understanding = visibleStage(thread.stage) === "understanding";
  const hasSubmittedTurn = Boolean(thread.messages?.some((message) => message.role === "student"));
  const attribution = resolveMistakeAttribution(item.errorReason, thread.messages);
  const latestAssistantMessage = [...(thread.messages ?? [])].reverse().find((message) => message.role === "assistant");

  const loadInspectorTools = () => {
    const key = `${thread.threadId}:${thread.messageCount}`;
    if (loadingTools || loadedToolsKey.current === key) return;
    loadedToolsKey.current = key;
    setLoadingTools(true);
    void loadTutorToolEvents(thread.threadId)
      .then((events) => setToolEvents(Array.isArray(events) ? events : []))
      .catch(() => {
        // 工具审计读取失败时不打断陪练主流程，保留已有四段护栏视图。
      })
      .finally(() => setLoadingTools(false));
  };

  const attachPhoto = async (file: File) => {
    try {
      const created = await inputState.create(state.studentInput, {}, file, canvasState);
      if (created.status === "confirmed") {
        await state.submit("answer", created.inputId);
        inputState.clear();
      }
    } catch {
      // The hook exposes a user-safe error beside the composer.
    }
  };

  const decidePhoto = async (decision: "confirm" | "correct" | "reject", correctedText?: string) => {
    try {
      const saved = await inputState.decide(decision, correctedText);
      if (!saved) return;
      if (decision === "reject") {
        inputState.clear();
      } else if (saved.status === "confirmed") {
        await state.submit("answer", saved.inputId);
        inputState.clear();
      }
    } catch {
      // Error text is rendered from the hook.
    }
  };

  const submitTurn = async (mode: "answer" | "help") => {
    if (mode === "answer" && canvasState) {
      const structured = buildStructuredAnswer(
        question,
        state.selectedOptions,
        state.blankAnswers,
        state.numericAnswer,
        state.drawConnections,
        state.subQuestionAnswers,
      );
      try {
        const saved = await inputState.create(
          state.studentInput,
          structured.interactionResult,
          undefined,
          canvasState,
        );
        await state.submit(mode, saved.inputId);
        setCanvasState(null);
        inputState.clear();
      } catch {
        // The hook exposes a user-safe error beside the composer.
      }
      return;
    }
    await state.submit(mode);
  };

  const submitSelfAssessment = async (reason: MistakeErrorReason) => {
    if (savingReason) return;
    setSavingReason(true);
    setReasonError("");
    try {
      // PATCH 是整体确认接口，必须带上现有字段一并写回，否则会把题干、
      // 分类等已确认内容清空。题干取值方式与确认页保持一致，避免把图片
      // Markdown 写回 prompt。
      await confirmMistake(item.mistakeId, {
        prompt: displayedPrompt(question),
        originalAnswer: item.originalAnswer,
        subject: item.subject,
        gradeBand: item.gradeBand,
        chapter: item.chapter,
        knowledgePoint: item.knowledgePoint,
        notes: item.notes,
        errorReason: reason,
      });
      setAssessmentResolved(true);
    } catch (requestError) {
      setReasonError(requestError instanceof Error ? requestError.message : "保存失败，请重试或直接跳过");
    } finally {
      setSavingReason(false);
    }
  };

  const skipSelfAssessment = () => {
    if (savingReason) return;
    setReasonError("");
    setAssessmentResolved(true);
  };

  return (
    <section className="tutor-layout">
      <aside className="tutor-question-card">
        <span className="eyebrow">原题</span>
        <div className="tutor-question-meta">
          <span>{item.chapter}</span><span>{item.knowledgePoint}</span>
        </div>
        {item.originalAnswer && <p><strong>原来的答案：</strong><RichText text={item.originalAnswer} /></p>}
        <QuestionAnswer
          question={question}
          selectedOptions={state.selectedOptions}
          blankAnswers={state.blankAnswers}
          numericAnswer={state.numericAnswer}
          drawConnections={state.drawConnections}
          subQuestionAnswers={state.subQuestionAnswers}
          onSelectOption={state.selectOption}
          onBlankChange={(id, value) => state.setBlankAnswers((current) => ({ ...current, [id]: value }))}
          onNumericChange={state.setNumericAnswer}
          onDrawConnectionsChange={state.setDrawConnections}
          onSubQuestionChange={(id, answer) => state.setSubQuestionAnswers((current) => ({ ...current, [id]: answer }))}
          readOnly={!understanding || !assessmentResolved}
        />
      </aside>

      <div className="tutor-chat-card">
        <ol className="tutor-stage-list" aria-label="辅导阶段">
          {STAGES.map((stage, index) => (
            <li key={stage.id} className={index < activeStage ? "complete" : index === activeStage ? "active" : "pending"}>
              <span>{index < activeStage ? "✓" : index + 1}</span>{stage.label}
            </li>
          ))}
        </ol>

        {!assessmentResolved ? (
          <div className="tutor-self-assessment">
            <div className="tutor-message assistant">
              <strong>Dotty</strong>
              <p>先说说你觉得错在哪？先自己判断，再看 Dotty 的分析——这一步本身就是训练。</p>
            </div>
            <fieldset className="error-reason-fieldset">
              <legend>这次为什么做错？</legend>
              <div>
                {ERROR_REASONS.map(([value, label, description]) => (
                  <label key={value} className={selectedReason === value ? "selected" : ""}>
                    <input
                      type="radio"
                      name="tutorErrorReason"
                      value={value}
                      checked={selectedReason === value}
                      disabled={savingReason}
                      onChange={() => setSelectedReason(value)}
                    />
                    <span><strong>{label}</strong><small>{description}</small></span>
                  </label>
                ))}
              </div>
            </fieldset>
            {reasonError && <Notice tone="danger">{reasonError}</Notice>}
            <div className="tutor-actions">
              <Button
                variant="accent"
                className="mistake-primary-action compact"
                busy={savingReason}
                disabled={!selectedReason}
                onClick={() => selectedReason && void submitSelfAssessment(selectedReason)}
              >
                {savingReason ? "正在保存…" : "确定，开始辅导"}
              </Button>
              <Button disabled={savingReason} onClick={skipSelfAssessment}>我说不好，直接开始</Button>
            </div>
          </div>
        ) : (
          <>
            <MistakeAttribution attribution={attribution} />
            <div className="tutor-messages" aria-live="polite">
              {!state.thread.messages?.length && (
                <div className="tutor-message assistant">
                  <strong>Dotty</strong>
                  <p>我们不急着看答案。你当时做到哪一步开始不确定？也可以直接重新作答。</p>
                </div>
              )}
              {state.thread.messages?.map((message) => (
                <div key={message.messageId} className={`tutor-message ${message.role}`}>
                  <strong>{message.role === "student" ? "我" : "Dotty"}</strong>
                  <p><RichText text={message.content} /></p>
                  {message.assessment && (
                    <small className={`assessment ${message.assessment}`}>
                      {assessmentLabel(message)}
                    </small>
                  )}
                  {message.role === "assistant" && <EvaluationEvidence evidence={messageEvidence(message.action)} question={question} />}
                </div>
              ))}
              <div ref={messagesEnd} />
            </div>

            {understanding && <TutorInputComposer
              value={state.studentInput}
              disabled={state.sending || inputState.sending}
              onChange={state.setStudentInput}
              onPhoto={(file) => void attachPhoto(file)}
              onSubmitShortcut={() => void submitTurn("answer")}
              canvasState={canvasState}
              onCanvasChange={setCanvasState}
            />}
            {understanding && inputState.input?.status === "needs_confirmation" && <TutorObservationReview input={inputState.input} disabled={inputState.sending} onDecision={(decision, text) => void decidePhoto(decision, text)} />}
            {understanding && (state.error || inputState.error) && <Notice tone="danger">{state.error || inputState.error}</Notice>}
            {understanding && <div className="tutor-actions">
              <Button disabled={state.sending || inputState.sending} onClick={() => void submitTurn("help")}>给我一点提示</Button>
              <Button variant="accent" className="mistake-primary-action compact" busy={state.sending} disabled={inputState.sending} onClick={() => void submitTurn("answer")}>
                {state.sending ? "正在思考…" : hasSubmittedTurn ? "重新提交" : "提交这一轮"}
              </Button>
            </div>}
            {understanding && <small className="tutor-context-note">仅保存结构化状态、摘要和必要消息；不会无限重放全部对话。</small>}
            {latestAssistantMessage && (
              <GuardrailInspector
                trace={buildTutorGuardrailTrace({
                  message: latestAssistantMessage,
                  stage: thread.stage,
                  mistakeStatus: item.status,
                  modelRun: item.questionPayload.modelRun,
                  question,
                  toolEvents,
                })}
                loadingTools={loadingTools}
                onExpand={loadInspectorTools}
              />
            )}
            {(thread.stage === "practice" || thread.stage === "verify") && (
              <VariationPractice
                mistakeId={item.mistakeId}
                autoStart
                autoContinue={autoContinue}
                onStageChange={state.setStage}
                onMastered={onMastered}
              />
            )}
          </>
        )}
      </div>
    </section>
  );
}
