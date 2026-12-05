import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { useLearnerId } from "../../api/identity";
import { loadPublishedPublication } from "../../api/publications";
import { requestHelp } from "../../api/tutoring";
import { assembleSubQuestionText, hasMeaningfulSubQuestionAnswer } from "../../answerAssembly";
import { LessonPlayer } from "../../lesson/LessonPlayer";
import { speak, stopSpeech } from "../../speech";
import { AppHeader } from "../../components/ui";
import type {
  ExerciseAttemptRecord,
  PublicationDetail,
  SubQuestionAnswer,
  TutorReply,
} from "../../types/index";
import { PaperLearningProgress } from "./PaperLearningProgress";
import { PaperQuestionProgress } from "./PaperQuestionProgress";
import { StudentPaperCompleted } from "./StudentPaperCompleted";
import { StudentQuestionWorkspace } from "./StudentQuestionWorkspace";
import { usePublishedLearningSession } from "./usePublishedLearningSession";
import { usePublishedPaperProgress } from "./usePublishedPaperProgress";
import "./student.css";

interface StudentQuestionDraft {
  studentInput: string;
  selectedOptions: string[];
  blankAnswers: Record<string, string>;
  numericAnswer: string;
  drawConnections: Array<[string, string]>;
  subQuestionAnswers: Record<string, SubQuestionAnswer>;
}

const EMPTY_DRAFT: StudentQuestionDraft = {
  studentInput: "",
  selectedOptions: [],
  blankAnswers: {},
  numericAnswer: "",
  drawConnections: [],
  subQuestionAnswers: {},
};

function draftFromAttempt(attempt?: ExerciseAttemptRecord, fallback?: StudentQuestionDraft): StudentQuestionDraft {
  const response = attempt?.response ?? {};
  const interaction = response.interactionResult;
  const structured = interaction && typeof interaction === "object" ? interaction as Record<string, unknown> : {};
  const selected = attempt ? structured.selectedOptions : fallback?.selectedOptions;
  const blanks = attempt ? structured.blankAnswers : fallback?.blankAnswers;
  const numeric = attempt ? structured.numericAnswer : fallback?.numericAnswer;
  const connections = attempt ? structured.connections : fallback?.drawConnections;
  const subAnswers = attempt ? structured.subQuestionAnswers : fallback?.subQuestionAnswers;
  return {
    studentInput: attempt ? (typeof response.text === "string" ? response.text : "") : (fallback?.studentInput ?? ""),
    selectedOptions: Array.isArray(selected) ? selected.filter((item): item is string => typeof item === "string") : [],
    blankAnswers: blanks && typeof blanks === "object" && !Array.isArray(blanks)
      ? Object.fromEntries(Object.entries(blanks).filter(([, value]) => typeof value === "string")) as Record<string, string>
      : {},
    numericAnswer: typeof numeric === "string" ? numeric : "",
    drawConnections: Array.isArray(connections)
      ? connections.filter((item): item is [string, string] => Array.isArray(item) && item.length === 2 && item.every((v) => typeof v === "string"))
      : [],
    subQuestionAnswers: subAnswers && typeof subAnswers === "object" && !Array.isArray(subAnswers)
      ? Object.fromEntries(Object.entries(subAnswers).filter(([, value]) => value && typeof value === "object")) as Record<string, SubQuestionAnswer>
      : {},
  };
}

function hasDraftInput(draft: StudentQuestionDraft): boolean {
  return Boolean(
    draft.studentInput
    || draft.selectedOptions.length
    || Object.keys(draft.blankAnswers).length
    || draft.numericAnswer
    || draft.drawConnections.length
    || Object.keys(draft.subQuestionAnswers).length,
  );
}

/**
 * 学生专用试卷播放器。
 *
 * 内容工作台的预览刻意不写学习遥测；只有本路由拥有真实学习会话、答案上传和离线重试队列。
 */
export function PublishedPaperApp() {
  const navigate = useNavigate();
  const learnerId = useLearnerId();
  const { publicationId = "" } = useParams();
  const [searchParams] = useSearchParams();
  const assignmentId = searchParams.get("assignmentId") || undefined;
  const serverSessionId = searchParams.get("sessionId") || undefined;
  const continuousMode = searchParams.get("continuous") === "1";
  const interactionScopeKey = `${learnerId}:${publicationId}:${assignmentId || "practice"}:${serverSessionId || ""}`;
  const [publication, setPublication] = useState<PublicationDetail | null>(null);
  const [questionIndex, setQuestionIndex] = useState(0);
  const [draft, setDraft] = useState<StudentQuestionDraft>(EMPTY_DRAFT);
  const [hintLevel, setHintLevel] = useState(0);
  const [showExplanation, setShowExplanation] = useState(false);
  const [mistakeNotice, setMistakeNotice] = useState("");
  const [reply, setReply] = useState<TutorReply | null>(null);
  const [pendingAdvance, setPendingAdvance] = useState<number | "completion" | null>(null);
  const [drafts, setDrafts] = useState<Record<string, StudentQuestionDraft>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reviewCompleted, setReviewCompleted] = useState(false);
  const [autoAdvancePaused, setAutoAdvancePaused] = useState(false);
  const [continuousAdvanceReady, setContinuousAdvanceReady] = useState(false);
  const learnerIdAtRender = useRef(learnerId);
  const interactionScopeRef = useRef(interactionScopeKey);
  const activeQuestionIdRef = useRef("");
  const interactionRequestId = useRef(0);
  const initializedPaperRef = useRef("");
  const explanationSectionRef = useRef<HTMLElement>(null);
  const wasShowingExplanationRef = useRef(false);
  const autoContinueAfterSyncScopeRef = useRef("");
  const { queueAttempt, syncMessage, mastery, attempts, pendingAttemptIds, sessionReady } = usePublishedLearningSession(
    publication?.publicationId,
    assignmentId,
    serverSessionId,
  );
  const pendingAttemptIdSet = new Set(pendingAttemptIds);
  const confirmedAttempts = attempts.filter((attempt) => !pendingAttemptIdSet.has(attempt.attemptId));
  const paperProgress = usePublishedPaperProgress(publication, confirmedAttempts);
  const paperHeader = (
    <AppHeader
      backTo="/learn"
      backLabel="返回今日"
      subtitle={publication?.title ?? "学生练习"}
      className="student-paper-header"
      actions={publication ? <span className="active-model live paper-sync-badge">{syncMessage}</span> : undefined}
    />
  );

  useLayoutEffect(() => {
    if (interactionScopeRef.current === interactionScopeKey) return;
    const identityChanged = learnerIdAtRender.current !== learnerId;
    interactionScopeRef.current = interactionScopeKey;
    learnerIdAtRender.current = learnerId;
    interactionRequestId.current += 1;
    activeQuestionIdRef.current = "";
    stopSpeech();
    if (identityChanged) {
      initializedPaperRef.current = "";
      autoContinueAfterSyncScopeRef.current = "";
    }
  }, [interactionScopeKey, learnerId]);

  useEffect(() => {
    if (learnerIdAtRender.current !== learnerId) return;
    setReply(null);
    setShowExplanation(false);
    setMistakeNotice("");
    setPendingAdvance(null);
    setAutoAdvancePaused(false);
    setContinuousAdvanceReady(false);
    setDrafts({});
    setDraft(EMPTY_DRAFT);
    setHintLevel(0);
  }, [interactionScopeKey, learnerId]);

  const payload = publication?.lessons[questionIndex]?.questionPayload ?? null;
  const currentQuestionId = payload?.question.id ?? "";
  const latestAttempt = payload ? paperProgress.latestAttempts.get(payload.question.id) : undefined;

  useEffect(() => {
    if (!publication || !sessionReady) return;
    const key = `${learnerId}:${publication.publicationId}:${assignmentId || "practice"}`;
    if (initializedPaperRef.current === key) return;
    initializedPaperRef.current = key;
    setReviewCompleted(false);
    setAutoAdvancePaused(false);
    setContinuousAdvanceReady(false);
    if (paperProgress.firstIncompleteIndex >= 0) setQuestionIndex(paperProgress.firstIncompleteIndex);
  }, [assignmentId, learnerId, publication, paperProgress.firstIncompleteIndex, sessionReady]);

  const restoreAttempt = (attempt?: ExerciseAttemptRecord, savedDraft?: StudentQuestionDraft) => {
    const next = draftFromAttempt(attempt, savedDraft);
    setDraft(next);
    setHintLevel(attempt?.hintLevel ?? 0);
    if (currentQuestionId) setDrafts((current) => ({ ...current, [currentQuestionId]: next }));
  };

  const patchDraft = (patch: Partial<StudentQuestionDraft>, clearFeedback = false) => {
    stopSpeech();
    const next = { ...draft, ...patch };
    setDraft(next);
    if (currentQuestionId) {
      setDrafts((current) => ({ ...current, [currentQuestionId]: { ...(current[currentQuestionId] ?? EMPTY_DRAFT), ...patch } }));
    }
    if (clearFeedback) {
      setReply(null);
      setError("");
    }
  };

  useEffect(() => {
    if (!publicationId) return;
    const controller = new AbortController();
    loadPublishedPublication(publicationId, controller.signal)
      .then(setPublication)
      .catch((requestError) => {
        if (!controller.signal.aborted) setError(requestError instanceof Error ? requestError.message : "练习加载失败");
      });
    return () => controller.abort();
  }, [publicationId]);

  useEffect(() => {
    activeQuestionIdRef.current = payload?.question.id ?? "";
  }, [payload?.question.id]);

  useEffect(() => {
    interactionRequestId.current += 1;
    stopSpeech();
    setDraft(EMPTY_DRAFT);
    setHintLevel(0);
    setReply(null);
    setShowExplanation(false);
    setMistakeNotice("");
    setLoading(false);
    setPendingAdvance(null);
    restoreAttempt(latestAttempt, latestAttempt ? undefined : drafts[currentQuestionId]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [questionIndex, payload?.question.id]);

  useEffect(() => {
    if (!latestAttempt || hasDraftInput(draft)) return;
    restoreAttempt(latestAttempt);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempts, payload?.question.id]);

  useEffect(() => () => {
    interactionRequestId.current += 1;
    stopSpeech();
  }, []);

  const askTutor = async (mode: "answer" | "help") => {
    if (!payload || loading) return;
    const requestLearnerId = learnerId;
    const requestScopeKey = interactionScopeKey;
    if (interactionScopeRef.current !== requestScopeKey) return;
    if (mode === "answer") {
      stopSpeech();
      setAutoAdvancePaused(false);
      setContinuousAdvanceReady(false);
    }
    const questionId = payload.question.id;
    const requestId = ++interactionRequestId.current;
    const isCurrentInteraction = () => requestId === interactionRequestId.current
      && learnerIdAtRender.current === requestLearnerId
      && interactionScopeRef.current === requestScopeKey;
    const questionType = payload.question.questionType;
    const { studentInput, selectedOptions, blankAnswers, numericAnswer, drawConnections, subQuestionAnswers } = draft;
    const interactionResult = payload.question.subQuestions?.length
      ? { subQuestionAnswers }
      : questionType === "fill-blank"
        ? { blankAnswers }
        : questionType === "numeric"
          ? { numericAnswer }
          : questionType === "multi-select" || questionType === "choice" || questionType === "true-false"
            ? { selectedOptions }
            : questionType === "draw-line" ? { connections: drawConnections } : undefined;
    const submittedInput = studentInput
      || assembleSubQuestionText(payload.question, subQuestionAnswers)
      || (questionType === "fill-blank" ? Object.values(blankAnswers).join("；") : "")
      || (questionType === "numeric" ? numericAnswer : "")
      || (selectedOptions.length ? `我选择${selectedOptions.join("、")}` : "")
      || (questionType === "draw-line" ? "我完成了画线作答" : "");
    if (mode === "answer" && !submittedInput.trim() && !drawConnections.length && !hasMeaningfulSubQuestionAnswer(subQuestionAnswers)) {
      setError("请先完成作答");
      return;
    }
    setLoading(true);
    setError("");
    if (mode === "help") setShowExplanation(true);
    const startedAt = performance.now();
    try {
      const response = await requestHelp({
        questionId,
        publicationId,
        studentInput: submittedInput,
        hintLevel,
        mode,
        interactionResult,
      });
      if (!isCurrentInteraction() || activeQuestionIdRef.current !== questionId) return;
      setReply(response);
      setHintLevel(response.nextHintLevel);
      if (mode === "help") speak(response.reply.replace(/\n/g, " "));
      if (mode === "answer" && response.guideContext.assessment) {
        const assessment = response.guideContext.assessment;
        const nextIndex = paperProgress.nextIncompleteIndex(questionIndex, questionId);
        if (assessment === "correct" && nextIndex === null) setPendingAdvance("completion");
        const attemptResult = await queueAttempt({
          attemptId: crypto.randomUUID(),
          questionId,
          response: { text: submittedInput, interactionResult: interactionResult ?? {} },
          assessment,
          hintLevel,
          durationMs: Math.round(performance.now() - startedAt),
          createdAt: Date.now() / 1000,
        });
        if (!isCurrentInteraction() || activeQuestionIdRef.current !== questionId) return;
        if (assessment === "correct") {
          if (attemptResult.status === "saved" && nextIndex !== null) setPendingAdvance(nextIndex);
          else if (attemptResult.status === "queued") {
            setPendingAdvance(null);
            setContinuousAdvanceReady(false);
          }
        } else {
          setShowExplanation(true);
          setMistakeNotice(attemptResult.status === "saved" && attemptResult.autoMistake
            ? "这道错题已自动加入错题本，不需要再次上传。"
            : "错题记录已在本机排队，网络恢复后会自动加入错题本。");
        }
        if (nextIndex === null && attemptResult.status === "saved" && (continuousMode || assessment === "correct")) {
          setPendingAdvance("completion");
          setContinuousAdvanceReady(true);
        }
      }
    } catch (requestError) {
      if (!isCurrentInteraction()) return;
      setError(requestError instanceof Error ? requestError.message : "请求失败");
    } finally {
      if (isCurrentInteraction()) setLoading(false);
    }
  };

  const changeQuestion = (nextIndex: number) => {
    interactionRequestId.current += 1;
    stopSpeech();
    setPendingAdvance(null);
    setAutoAdvancePaused(false);
    setContinuousAdvanceReady(false);
    setQuestionIndex(nextIndex);
  };

  useEffect(() => {
    if (pendingAdvance === null || autoAdvancePaused) return;
    const scheduledScopeKey = interactionScopeKey;
    const timer = window.setTimeout(() => {
      if (interactionScopeRef.current !== scheduledScopeKey) return;
      if (pendingAdvance !== "completion") changeQuestion(pendingAdvance);
      else if (continuousMode && continuousAdvanceReady) navigate("/learn/continue");
      setPendingAdvance(null);
    }, 2500);
    return () => window.clearTimeout(timer);
  }, [autoAdvancePaused, continuousAdvanceReady, continuousMode, interactionScopeKey, navigate, pendingAdvance]);

  useEffect(() => {
    const scope = `${learnerId}:${publicationId}:${assignmentId || "practice"}`;
    if (autoContinueAfterSyncScopeRef.current !== scope) autoContinueAfterSyncScopeRef.current = "";
    if (!continuousMode || !sessionReady || !paperProgress.completed || syncMessage !== "离线学习记录已补传"
      || autoContinueAfterSyncScopeRef.current === scope) return;
    autoContinueAfterSyncScopeRef.current = scope;
    if (interactionScopeRef.current === interactionScopeKey && learnerIdAtRender.current === learnerId) {
      navigate("/learn/continue");
    }
  }, [assignmentId, continuousMode, interactionScopeKey, learnerId, navigate, paperProgress.completed, publicationId, sessionReady, syncMessage]);

  useEffect(() => {
    if (showExplanation && !wasShowingExplanationRef.current) {
      let prefersReducedMotion = false;
      try { prefersReducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false; } catch { /* ignore */ }
      explanationSectionRef.current?.scrollIntoView({ behavior: prefersReducedMotion ? "auto" : "smooth", block: "nearest" });
    }
    wasShowingExplanationRef.current = showExplanation;
  }, [showExplanation]);

  const selectOption = (label: string, answerText: string) => {
    const multiple = payload?.question.questionType === "multi-select" || payload?.question.selectionMode === "multiple";
    const next = multiple
      ? (draft.selectedOptions.includes(label) ? draft.selectedOptions.filter((item) => item !== label) : [...draft.selectedOptions, label])
      : [label];
    patchDraft({
      selectedOptions: next,
      studentInput: `我选择${next.join("、")}${answerText && !multiple ? `：${answerText}` : ""}`,
    }, true);
  };

  if (error && !publication) return (
    <main className="app-shell student-paper-shell">
      {paperHeader}
      <section className="student-paper-route-state" role="alert"><strong>无法打开练习</strong><span>{error}</span></section>
    </main>
  );
  if (!publication || !payload || !sessionReady) return (
    <main className="app-shell student-paper-shell">
      {paperHeader}
      <section className="student-paper-route-state" role="status"><span>正在打开练习…</span></section>
    </main>
  );

  return (
    <main className="app-shell student-paper-shell">
      {paperHeader}
      <PaperQuestionProgress
        lessons={publication.lessons}
        currentIndex={questionIndex}
        latestAttempts={paperProgress.latestAttempts}
        onJump={changeQuestion}
      />
      <PaperLearningProgress knowledgePointId={publication.lessons[questionIndex].knowledgePointId} mastery={mastery} />
      {paperProgress.completed && !reviewCompleted && pendingAdvance !== "completion" ? (
        <StudentPaperCompleted
          questionCount={publication.lessons.length}
          onBack={() => navigate("/learn")}
          syncMessage={syncMessage}
          onReview={() => { setReviewCompleted(true); setQuestionIndex(0); }}
        />
      ) : (
        <StudentQuestionWorkspace
          payload={payload}
          questionIndex={questionIndex}
          questionCount={publication.lessons.length}
          loading={loading}
          selectedOptions={draft.selectedOptions}
          blankAnswers={draft.blankAnswers}
          numericAnswer={draft.numericAnswer}
          drawConnections={draft.drawConnections}
          subQuestionAnswers={draft.subQuestionAnswers}
          studentInput={draft.studentInput}
          error={error}
          reply={reply}
          mistakeNotice={mistakeNotice}
          hasSubmitted={Boolean(latestAttempt)}
          lastAssessment={latestAttempt?.assessment}
          autoAdvancing={pendingAdvance !== null}
          autoAdvancePaused={autoAdvancePaused}
          finishingPaper={pendingAdvance === "completion"}
          onAdvanceNow={() => {
            if (interactionScopeRef.current !== interactionScopeKey || learnerIdAtRender.current !== learnerId) return;
            setAutoAdvancePaused(false);
            if (pendingAdvance !== null) {
              if (pendingAdvance !== "completion") changeQuestion(pendingAdvance);
              else if (continuousMode && continuousAdvanceReady) navigate("/learn/continue");
              setPendingAdvance(null);
            }
          }}
          onPauseAutoAdvance={() => setAutoAdvancePaused(true)}
          onPrevious={() => changeQuestion(Math.max(0, questionIndex - 1))}
          onNext={() => changeQuestion(Math.min(publication.lessons.length - 1, questionIndex + 1))}
          onSelectOption={selectOption}
          onBlankChange={(id, value) => patchDraft({ blankAnswers: { ...draft.blankAnswers, [id]: value } })}
          onNumericChange={(numericAnswer) => patchDraft({ numericAnswer })}
          onDrawConnectionsChange={(drawConnections) => patchDraft({ drawConnections })}
          onSubQuestionChange={(id, answer) => patchDraft({ subQuestionAnswers: { ...draft.subQuestionAnswers, [id]: answer } }, true)}
          onStudentInputChange={(studentInput) => patchDraft({ studentInput })}
          onSubmit={() => void askTutor("answer")}
          onHelp={() => void askTutor("help")}
          onOpenMistakes={() => navigate("/mistakes")}
        />
      )}
      {showExplanation && (
        <section ref={explanationSectionRef} className="student-explanation-section" aria-label="分步讲解">
          <div className="student-explanation-heading">
            <span className="eyebrow">按需讲解</span>
            <h2>换一种方式理解这道题</h2>
            <p>讲解只在你请求提示或答案需要修正时出现。</p>
          </div>
          <LessonPlayer payload={payload} studentMode />
        </section>
      )}
    </main>
  );
}
