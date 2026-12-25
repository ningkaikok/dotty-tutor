import type { ModelRun, Question, TutorMessage, TutorReply, TutorStage, TutorToolEvent } from "../types/index";

export type GuardrailBoundary = "nondeterministic" | "deterministic" | "storage";

export interface GuardrailFact {
  label: string;
  value: string;
}

export interface GuardrailStepView {
  id: "generation" | "state-machine" | "verification" | "evidence";
  stepNumber: 1 | 2 | 3 | 4;
  title: string;
  boundary: GuardrailBoundary;
  boundaryLabel: string;
  statusLabel: string;
  summary: string;
  facts: GuardrailFact[];
}

export interface GuardrailToolEventView {
  eventId: string;
  toolName: string;
  decision: string;
  executionStatus: string;
  reason: string;
  policyVersion: string;
}

export interface GuardrailTraceView {
  headline: string;
  summaryBadges: string[];
  steps: GuardrailStepView[];
  toolEvents: GuardrailToolEventView[];
}

const STAGE_NAMES: Record<TutorStage, string> = {
  diagnose: "诊断卡点",
  explain: "解释误区",
  practice: "引导练习",
  verify: "变式验证",
};

const INTENT_NAMES: Record<string, string> = {
  "submit-answer": "提交答案",
  "confirm-ready": "确认进入练习",
  "request-hint": "请求提示",
  "request-explanation": "请求讲解",
  "check-step": "核对步骤",
  "challenge-answer": "质疑判定",
  "request-example": "请求例题",
  "express-confusion": "表达困惑",
  "off-topic": "偏离当前题",
};

const STRATEGY_NAMES: Record<string, string> = {
  "choice-set-match": "选项集合精确比对",
  "fill-blank-parts": "逐空结构化判题",
  "numeric-tolerance": "数值容差 + 受限 SymPy AST 等价判等",
  "short-answer-text-match": "规范化文本 + 受限 SymPy AST 判等",
  "line-connections": "画线连结集合比对",
  "sub-question-parts": "多小问独立分项判定",
};

const REPLY_SOURCE_NAMES: Record<string, string> = {
  "model-generated": "语言模型生成",
  "answer-check": "确定性判题直返",
  "stored-guide-card": "预存分层引导卡回退",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function formatAssessment(assessment?: string): string {
  if (assessment === "correct") return "correct · 通过";
  if (assessment === "incorrect") return "incorrect · 拦截待修";
  if (assessment === "partial") return "partial · 部分匹配";
  return "guided · 仅启发引导";
}

function formatModelLabel(modelRun?: ModelRun | Record<string, unknown> | null): string {
  if (!isRecord(modelRun)) return "受控 Runtime";
  const provider = asString(modelRun.provider);
  const model = asString(modelRun.model);
  if (provider && model) return `${provider} / ${model}`;
  return provider || model || "受控 Runtime";
}

function extractSolverVerification(question?: Question | Record<string, unknown>): GuardrailFact[] {
  if (!isRecord(question)) return [];
  const verification = isRecord(question.verification) ? question.verification : null;
  if (!verification) return [];
  const solverCheck = isRecord(verification.solverCheck) ? verification.solverCheck : null;
  const facts: GuardrailFact[] = [];
  const solverStatus = asString(solverCheck?.status);
  if (solverStatus) {
    const statusLabel = solverStatus === "agree"
      ? "一致 (agree)"
      : solverStatus === "disagree"
        ? "冲突已拦截 (disagree)"
        : "转人工复核 (undecidable)";
    facts.push({ label: "SymPy 核验", value: statusLabel });
  }
  const solverVersion = asString(solverCheck?.solverVersion);
  if (solverVersion) {
    facts.push({ label: "求解器版本", value: solverVersion });
  }
  return facts;
}

function extractEvidenceFacts(evidence?: Record<string, unknown>): {
  strategyLabel: string;
  facts: GuardrailFact[];
} {
  if (!isRecord(evidence)) {
    return { strategyLabel: "未触发结构化判题（自由对话或求助）", facts: [] };
  }
  const strategy = asString(evidence.strategy);
  const strategyLabel = STRATEGY_NAMES[strategy] || strategy || "结构化判题";
  const facts: GuardrailFact[] = [];
  const version = asString(evidence.evaluatorVersion);
  if (version) facts.push({ label: "判题器版本", value: version });
  if (strategy === "numeric-tolerance") {
    const tol = asNumber(evidence.tolerance);
    facts.push({ label: "容差范围", value: tol && tol > 0 ? `±${tol}` : "严格等价 / SymPy 符号比对" });
  } else if (strategy === "choice-set-match") {
    const submitted = Array.isArray(evidence.submittedLabels) ? evidence.submittedLabels.map(String) : [];
    facts.push({ label: "提交选项", value: submitted.length ? submitted.join("、") : "空" });
  } else if (strategy === "fill-blank-parts") {
    const total = asNumber(evidence.totalBlanks);
    const matched = asNumber(evidence.matchedCount);
    if (total !== null && matched !== null) {
      facts.push({ label: "填空命中", value: `${matched} / ${total}` });
    }
  } else if (strategy === "sub-question-parts") {
    const gradable = asNumber(evidence.gradableCount);
    const matched = asNumber(evidence.matchedCount);
    if (gradable !== null && matched !== null) {
      facts.push({ label: "可判分小问", value: `${matched} / ${gradable}` });
    }
    if (typeof evidence.masteryEligible === "boolean") {
      facts.push({ label: "计入掌握度", value: evidence.masteryEligible ? "允许" : "否（含待辅导项）" });
    }
  }
  return { strategyLabel, facts };
}

function normalizeToolEvents(events?: TutorToolEvent[]): GuardrailToolEventView[] {
  if (!Array.isArray(events)) return [];
  return events.slice(-5).map((event) => ({
    eventId: event.eventId,
    toolName: event.toolName,
    decision: event.decision,
    executionStatus: event.executionStatus,
    reason: event.reason,
    policyVersion: event.policyVersion,
  }));
}

export interface TutorGuardrailInput {
  message: TutorMessage;
  stage: TutorStage;
  mistakeStatus?: string;
  modelRun?: ModelRun | null;
  question?: Question;
  toolEvents?: TutorToolEvent[];
}

/**
 * 将错题陪练最近一轮服务端动作投影为四段护栏透视图，绝不暴露标准答案。
 */
export function buildTutorGuardrailTrace({
  message,
  stage,
  mistakeStatus,
  modelRun,
  question,
  toolEvents,
}: TutorGuardrailInput): GuardrailTraceView {
  const action = isRecord(message.action) ? message.action : {};
  const plan = isRecord(action.tutorTurnPlan) ? action.tutorTurnPlan : {};
  const audit = isRecord(plan.audit) ? plan.audit : {};
  const intent = isRecord(plan.intent) ? plan.intent : {};
  const misconception = isRecord(plan.misconception) ? plan.misconception : {};
  const dedup = isRecord(action.deduplication) ? action.deduplication : {};
  const evidence = isRecord(plan.evaluationEvidence) ? plan.evaluationEvidence : undefined;

  const replySource = asString(plan.replySource) || "model-generated";
  const previousStage = (asString(action.previousStage) as TutorStage) || stage;
  const nextStage = (asString(action.nextStage) as TutorStage) || stage;
  const stageMoved = previousStage !== nextStage;
  const assessmentAuthority = asString(audit.assessmentAuthority) || "guided";
  const intentId = asString(intent.id);
  const intentConfidence = asNumber(intent.confidence);
  const teachingAction = asString(plan.teachingAction);

  const generationFacts: GuardrailFact[] = [
    { label: "回复来源", value: REPLY_SOURCE_NAMES[replySource] || replySource },
    { label: "模型运行时", value: formatModelLabel(modelRun) },
  ];
  const dedupStatus = asString(dedup.status);
  if (dedupStatus) {
    const retries = asNumber(dedup.retryCount) ?? 0;
    generationFacts.push({
      label: "去重守卫",
      value: `${dedupStatus}${retries > 0 ? `（重试 ${retries} 次）` : ""}`,
    });
  }

  const stateFacts: GuardrailFact[] = [
    { label: "阶段流转", value: stageMoved ? `${previousStage} → ${nextStage}` : `保持 ${nextStage}` },
    { label: "模型越权", value: "禁止（modelMayOverride = false）" },
  ];
  if (intentId) {
    const conf = intentConfidence !== null ? ` (${Math.round(intentConfidence * 100)}%)` : "";
    stateFacts.unshift({ label: "意图识别", value: `${INTENT_NAMES[intentId] || intentId}${conf}` });
  }
  if (teachingAction) {
    stateFacts.push({ label: "教学策略", value: teachingAction });
  }

  const { strategyLabel, facts: evidenceFacts } = extractEvidenceFacts(evidence);
  const solverFacts = extractSolverVerification(question);
  const verificationFacts: GuardrailFact[] = [
    { label: "裁决权限", value: assessmentAuthority === "deterministic" ? "确定性判题器" : "启发引导（不改判题）" },
    { label: "判题策略", value: strategyLabel },
    ...evidenceFacts,
    ...solverFacts,
  ];

  const misconceptionConfirmed = audit.misconceptionConfirmed === true || misconception.needsConfirmation === false;
  const misconceptionCategory = asString(misconception.category);
  const storageFacts: GuardrailFact[] = [
    { label: "本轮结果", value: formatAssessment(message.assessment) },
    {
      label: "掌握度写权限",
      value: mistakeStatus === "mastered" ? "已通过变式验证" : "锁死（须过变式验证）",
    },
  ];
  if (misconceptionCategory) {
    storageFacts.push({
      label: "AI 错因门禁",
      value: misconceptionConfirmed ? `通过门禁（${misconceptionCategory}）` : `待确认假设（未覆盖既有归因）`,
    });
  }

  const normalizedTools = normalizeToolEvents(toolEvents);
  const badges = [
    assessmentAuthority === "deterministic" ? "确定性判题" : "启发引导",
    stageMoved ? `${STAGE_NAMES[previousStage] ?? previousStage} → ${STAGE_NAMES[nextStage] ?? nextStage}` : `阶段：${STAGE_NAMES[nextStage] ?? nextStage}`,
    "modelMayOverride=false",
  ];

  return {
    headline: "本轮 AI 护栏执行链路",
    summaryBadges: badges,
    steps: [
      {
        id: "generation",
        stepNumber: 1,
        title: "模型生成与表达",
        boundary: "nondeterministic",
        boundaryLabel: "非确定性",
        statusLabel: REPLY_SOURCE_NAMES[replySource] || replySource,
        summary: "模型仅负责生成启发式讲解与追问，不拥有判题或流转权限。",
        facts: generationFacts,
      },
      {
        id: "state-machine",
        stepNumber: 2,
        title: "意图识别与状态机门禁",
        boundary: "deterministic",
        boundaryLabel: "确定性代码",
        statusLabel: stageMoved ? `推进至 ${nextStage}` : `停留在 ${nextStage}`,
        summary: "StatefulTutor 独占阶段转移，拦截模型跳阶段或顺着话术直接结束辅导。",
        facts: stateFacts,
      },
      {
        id: "verification",
        stepNumber: 3,
        title: "确定性判题与符号验算",
        boundary: "deterministic",
        boundaryLabel: "确定性代码",
        statusLabel: assessmentAuthority === "deterministic" ? "程序已裁决" : "无结构化答案",
        summary: "数值、集合、填空与数学式由受限 AST + SymPy 规则核验，判不出时落为待复核。",
        facts: verificationFacts,
      },
      {
        id: "evidence",
        stepNumber: 4,
        title: "证据入库与掌握度边界",
        boundary: "storage",
        boundaryLabel: "PostgreSQL 事实",
        statusLabel: mistakeStatus === "mastered" ? "已掌握" : "等待变式验证",
        summary: "每轮消息与门禁结果原子持久化；自由对话绝不直接写入 mastered。",
        facts: storageFacts,
      },
    ],
    toolEvents: normalizedTools,
  };
}

export interface PaperGuardrailInput {
  reply: TutorReply;
  question: Question;
  modelRun?: ModelRun | null;
  lastAssessment?: string;
  mistakeNotice?: string;
}

/**
 * 将已发布试卷做题反馈投影为四段护栏透视图，绝不暴露标准答案。
 */
export function buildPaperGuardrailTrace({
  reply,
  question,
  modelRun,
  lastAssessment,
  mistakeNotice,
}: PaperGuardrailInput): GuardrailTraceView {
  const assessment = reply.guideContext.assessment ?? lastAssessment;
  const authority = reply.guideContext.assessmentAuthority ?? (reply.guideContext.evaluationEvidence ? "deterministic" : "guided");
  const evidence = isRecord(reply.guideContext.evaluationEvidence)
    ? (reply.guideContext.evaluationEvidence as Record<string, unknown>)
    : undefined;
  const { strategyLabel, facts: evidenceFacts } = extractEvidenceFacts(evidence);
  const solverFacts = extractSolverVerification(question);

  const generationFacts: GuardrailFact[] = [
    { label: "回复来源", value: REPLY_SOURCE_NAMES[reply.source] || reply.source },
    { label: "题目生产模型", value: formatModelLabel(modelRun) },
  ];
  if (modelRun?.fallback) {
    generationFacts.push({ label: "回退标记", value: "已触发安全回退" });
  }

  const gateFacts: GuardrailFact[] = [
    { label: "提示层级", value: `Level ${reply.nextHintLevel}` },
    { label: "画布动作", value: reply.canvasAction },
    { label: "客户端伪造防护", value: "服务端按发布快照解析知识点与判题" },
  ];

  const verificationFacts: GuardrailFact[] = [
    { label: "裁决权限", value: authority === "deterministic" ? "确定性判题器" : "仅提示 / 引导" },
    { label: "判题策略", value: strategyLabel },
    ...evidenceFacts,
    ...solverFacts,
  ];

  const storageFacts: GuardrailFact[] = [
    { label: "本次判定", value: formatAssessment(assessment) },
    { label: "掌握度算法", value: "Mastery v2（按不同题最新证据派生，非 EMA）" },
    {
      label: "错题联动",
      value: mistakeNotice ? "已幂等写入待确认错题本" : assessment === "correct" ? "无需入错题本" : "等待结构化作答证据",
    },
  ];

  return {
    headline: "本次作答 AI 护栏执行链路",
    summaryBadges: [
      authority === "deterministic" ? "确定性判题" : "分层提示",
      formatAssessment(assessment),
      "Mastery v2",
    ],
    steps: [
      {
        id: "generation",
        stepNumber: 1,
        title: "模型反馈与引导",
        boundary: "nondeterministic",
        boundaryLabel: "非确定性",
        statusLabel: REPLY_SOURCE_NAMES[reply.source] || reply.source,
        summary: "模型负责把判定结果转成易懂提示，不能篡改确定性对错。",
        facts: generationFacts,
      },
      {
        id: "state-machine",
        stepNumber: 2,
        title: "提示门禁与会话契约",
        boundary: "deterministic",
        boundaryLabel: "确定性代码",
        statusLabel: `提示 L${reply.nextHintLevel}`,
        summary: "分层提示受代码步进控制，作答绑定不可变发布快照与幂等 attemptId。",
        facts: gateFacts,
      },
      {
        id: "verification",
        stepNumber: 3,
        title: "确定性判题与符号验算",
        boundary: "deterministic",
        boundaryLabel: "确定性代码",
        statusLabel: authority === "deterministic" ? "程序已裁决" : "求助未判分",
        summary: "结构化题型与数值式走确定性规则与受限 SymPy AST 判等，不暴露标准答案。",
        facts: verificationFacts,
      },
      {
        id: "evidence",
        stepNumber: 4,
        title: "不可变证据入库",
        boundary: "storage",
        boundaryLabel: "PostgreSQL 事实",
        statusLabel: formatAssessment(assessment),
        summary: "作答作为不可变事实落库，掌握度与错题本均由服务端证据实时派生。",
        facts: storageFacts,
      },
    ],
    toolEvents: [],
  };
}
