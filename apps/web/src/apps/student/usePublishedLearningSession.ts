import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  createLearningSession,
  loadLearningMastery,
  loadLearningSession,
  recordExerciseAttempt,
  syncExerciseAttempts,
} from "../../api/learning";
import type { ExerciseAttemptInput, ExerciseAttemptRecord, MasteryState, MistakeItem } from "../../types/index";
import { useLearnerId } from "../../api/identity";
import {
  enqueuePendingAttempt,
  OfflineAttemptQueueStorageError,
  readPendingAttempts,
  removePendingAttempts,
  type OfflineAttemptScope,
} from "./offlineAttemptQueue";
import {
  isLearningSessionForScope,
  learningSessionStorageKey,
  type LearningSessionScope,
} from "./learningSessionStorage";

export interface AttemptQueueResult {
  status: "saved" | "queued";
  autoMistake?: MistakeItem | null;
}

function safeStorageSet(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* online session remains usable */ }
}

function safeStorageRemove(key: string) {
  try { localStorage.removeItem(key); } catch { /* ignore blocked storage */ }
}

async function openOrRecoverSession(
  publicationId: string,
  assignmentId: string | undefined,
  learnerId: string,
  preferredSessionId?: string,
) {
  const scope: LearningSessionScope = { learnerId, publicationId, assignmentId };
  const sessionKey = learningSessionStorageKey(scope);
  if (preferredSessionId) {
    try {
      const preferred = await loadLearningSession(preferredSessionId);
      if (isLearningSessionForScope(preferred, scope)) {
        safeStorageSet(sessionKey, preferred.sessionId);
        return { session: preferred, replacedSessionId: "" };
      }
    } catch {
      // Stale or cross-scope URL hint falls through to the learner-scoped pointer.
    }
  }
  let existingSessionId = "";
  let replacedSessionId = "";
  try { existingSessionId = localStorage.getItem(sessionKey) || ""; } catch { /* ignore blocked storage */ }
  if (existingSessionId) {
    try {
      const session = await loadLearningSession(existingSessionId);
      if (isLearningSessionForScope(session, scope)) {
        return { session, replacedSessionId: "" };
      }
      safeStorageRemove(sessionKey);
      existingSessionId = "";
    } catch {
      safeStorageRemove(sessionKey);
      replacedSessionId = existingSessionId;
    }
  }
  const session = await createLearningSession({ learnerId, publicationId, assignmentId });
  safeStorageSet(sessionKey, session.sessionId);
  return { session, replacedSessionId };
}

async function flushPending(scope: OfflineAttemptScope, replacedSessionId = ""): Promise<string[]> {
  const pending = readPendingAttempts(scope, { replacedSessionId });
  if (!pending.length) return [];
  try {
    await syncExerciseAttempts(scope.sessionId, pending.map((item) => item.attempt));
  } catch {
    return [];
  }
  const attemptIds = pending.map((item) => item.attempt.attemptId);
  removePendingAttempts(scope, attemptIds);
  return attemptIds;
}

/**
 * 管理一份已发布试卷的持久会话与离线重试策略。
 *
 * 状态机独立于页面，防止内容工作台预览状态再次与真实学生遥测耦合。attemptId 是幂等键：
 * 本地队列可重复发送，但服务端只累计一次掌握度。
 */
export function usePublishedLearningSession(
  publicationId: string | undefined,
  assignmentId?: string,
  preferredSessionId?: string,
) {
  const learnerId = useLearnerId();
  const scopeKey = `${learnerId}:${publicationId ?? ""}:${assignmentId || "practice"}:${preferredSessionId || ""}`;
  const scopeKeyRef = useRef(scopeKey);
  useLayoutEffect(() => { scopeKeyRef.current = scopeKey; }, [scopeKey]);
  const [loadedScopeKey, setLoadedScopeKey] = useState(scopeKey);
  const sessionRequestRef = useRef<{ sessionKey: string; promise: ReturnType<typeof openOrRecoverSession> } | null>(null);
  const [sessionId, setSessionId] = useState("");
  const [syncMessage, setSyncMessage] = useState("正在连接学习记录…");
  const [mastery, setMastery] = useState<MasteryState[]>([]);
  const [attempts, setAttempts] = useState<ExerciseAttemptRecord[]>([]);
  const [pendingAttemptIds, setPendingAttemptIds] = useState<string[]>([]);
  const [sessionReady, setSessionReady] = useState(false);
  const replacedSessionIdRef = useRef("");
  const flushInFlightRef = useRef<Promise<string[]> | null>(null);

  const mergeMastery = useCallback((next: MasteryState) => {
    setMastery((current) => [
      next,
      ...current.filter((item) => item.knowledgePointId !== next.knowledgePointId),
    ]);
  }, []);

  useEffect(() => {
    if (!publicationId) return;
    let cancelled = false;
    setSessionId("");
    setAttempts([]);
    setMastery([]);
    setPendingAttemptIds([]);
    setSessionReady(false);
    setSyncMessage("正在连接学习记录…");
    const sessionKey = `${learnerId}:${publicationId}:${assignmentId || "practice"}:${preferredSessionId || ""}`;
    setLoadedScopeKey(scopeKey);
    const existingRequest = sessionRequestRef.current?.sessionKey === sessionKey
      ? sessionRequestRef.current.promise
      : null;
    const sessionRequest = existingRequest ?? openOrRecoverSession(publicationId, assignmentId, learnerId, preferredSessionId);
    if (!existingRequest) sessionRequestRef.current = { sessionKey, promise: sessionRequest };
    void sessionRequest.then(async ({ session, replacedSessionId }) => {
      if (cancelled) return;
      setSessionId(session.sessionId);
      replacedSessionIdRef.current = replacedSessionId;
      const scope: OfflineAttemptScope = { learnerId, publicationId, sessionId: session.sessionId };
      const savedAttempts = session.attempts ?? [];
      const savedAttemptIds = new Set(savedAttempts.map((attempt) => attempt.attemptId));
      const queuedAttempts = readPendingAttempts(scope, { replacedSessionId })
        .filter((item) => !savedAttemptIds.has(item.attempt.attemptId));
      setAttempts([...savedAttempts, ...queuedAttempts.map((item) => item.attempt)]);
      setPendingAttemptIds(queuedAttempts.map((item) => item.attempt.attemptId));
      setSessionReady(true);
      const deliveredIds = await flushPending(scope, replacedSessionId);
      if (!cancelled) {
        setPendingAttemptIds((current) => current.filter((id) => !deliveredIds.includes(id)));
        setSyncMessage(deliveredIds.length ? "离线学习记录已补传" : "学习记录已同步");
      }
      if (deliveredIds.length) {
        void loadLearningSession(session.sessionId).then((latest) => {
          if (!cancelled) setAttempts(latest.attempts ?? []);
        }).catch(() => undefined);
      }
      void loadLearningMastery(learnerId).then((items) => {
        if (!cancelled) setMastery(items);
      }).catch(() => undefined);
    }).catch((requestError) => {
      if (!cancelled) {
        setSessionReady(true);
        setSyncMessage(requestError instanceof OfflineAttemptQueueStorageError
          ? requestError.message
          : "学习记录暂未连接，答案会在本机排队");
      }
    });
    return () => { cancelled = true; };
  }, [assignmentId, learnerId, preferredSessionId, publicationId, scopeKey]);

  useEffect(() => {
    if (!publicationId || !sessionReady || loadedScopeKey !== scopeKey) return;
    let cancelled = false;
    const flush = () => {
      if (flushInFlightRef.current) return;
      let flushedSessionId = sessionId;
      const request = (async () => {
        let activeSessionId = sessionId;
        if (!activeSessionId) {
          const recovered = await openOrRecoverSession(publicationId, assignmentId, learnerId, preferredSessionId);
          if (cancelled) return [];
          activeSessionId = recovered.session.sessionId;
          replacedSessionIdRef.current = recovered.replacedSessionId;
          setSessionId(activeSessionId);
          setAttempts(recovered.session.attempts ?? []);
        }
        flushedSessionId = activeSessionId;
        return flushPending({ learnerId, publicationId, sessionId: activeSessionId }, replacedSessionIdRef.current);
      })()
        .then((delivered) => {
          if (!cancelled && delivered.length) {
            setPendingAttemptIds((current) => current.filter((id) => !delivered.includes(id)));
            setSyncMessage("离线学习记录已补传");
            void loadLearningSession(flushedSessionId).then((latest) => {
              if (!cancelled) setAttempts(latest.attempts ?? []);
            }).catch(() => undefined);
            void loadLearningMastery(learnerId).then((items) => {
              if (!cancelled) setMastery(items);
            }).catch(() => undefined);
          }
          return delivered;
        })
        .catch((requestError) => {
          if (!cancelled && requestError instanceof OfflineAttemptQueueStorageError) {
            setSyncMessage(requestError.message);
          }
          return [];
        })
        .finally(() => { flushInFlightRef.current = null; });
      flushInFlightRef.current = request;
    };
    const handleVisibility = () => { if (document.visibilityState === "visible") flush(); };
    window.addEventListener("online", flush);
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      cancelled = true;
      window.removeEventListener("online", flush);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [assignmentId, learnerId, loadedScopeKey, preferredSessionId, publicationId, scopeKey, sessionId, sessionReady]);

  const queueAttempt = useCallback(async (attempt: ExerciseAttemptInput): Promise<AttemptQueueResult> => {
    const requestScopeKey = scopeKey;
    const isCurrentScope = () => scopeKeyRef.current === requestScopeKey;
    if (!isCurrentScope()) throw new Error("学习身份已切换，请重新打开练习");

    const enqueueOrRollback = (activeSessionId: string, queuedMessage: string): AttemptQueueResult => {
      try {
        enqueuePendingAttempt({ learnerId, publicationId: publicationId ?? "", sessionId: activeSessionId }, attempt);
      } catch (requestError) {
        if (isCurrentScope()) {
          setAttempts((current) => current.filter((item) => item.attemptId !== attempt.attemptId));
          setPendingAttemptIds((current) => current.filter((id) => id !== attempt.attemptId));
          if (requestError instanceof OfflineAttemptQueueStorageError) setSyncMessage(requestError.message);
        }
        throw requestError;
      }
      if (isCurrentScope()) setSyncMessage(queuedMessage);
      return { status: "queued" };
    };

    setAttempts((current) => [...current.filter((item) => item.attemptId !== attempt.attemptId), attempt]);
    setPendingAttemptIds((current) => current.includes(attempt.attemptId) ? current : [...current, attempt.attemptId]);
    if (!sessionId) {
      return enqueueOrRollback("", "学习会话尚未连接，答案已暂存");
    }
    try {
      const result = await recordExerciseAttempt(sessionId, attempt);
      if (!isCurrentScope()) return { status: "saved", autoMistake: result.autoMistake };
      setPendingAttemptIds((current) => current.filter((id) => id !== attempt.attemptId));
      mergeMastery(result.mastery);
      setSyncMessage("学习记录已同步");
      return { status: "saved", autoMistake: result.autoMistake };
    } catch {
      return enqueueOrRollback(sessionId, "网络暂时不可用，记录已排队，稍后自动补传");
    }
  }, [learnerId, mergeMastery, publicationId, scopeKey, sessionId]);

  const scopeReady = loadedScopeKey === scopeKey;
  return {
    queueAttempt,
    syncMessage: scopeReady ? syncMessage : "正在连接学习记录…",
    mastery: scopeReady ? mastery : [],
    attempts: scopeReady ? attempts : [],
    pendingAttemptIds: scopeReady ? pendingAttemptIds : [],
    sessionReady: scopeReady && sessionReady,
  };
}
