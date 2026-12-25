// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GuardrailInspector } from "./GuardrailInspector";
import type { GuardrailTraceView } from "./guardrailInspectorView";

afterEach(() => {
  cleanup();
});

const SAMPLE_TRACE: GuardrailTraceView = {
  headline: "本轮 AI 护栏执行链路",
  summaryBadges: ["确定性判题", "解释误区 → 引导练习", "modelMayOverride=false"],
  steps: [
    {
      id: "generation",
      stepNumber: 1,
      title: "模型生成与表达",
      boundary: "nondeterministic",
      boundaryLabel: "非确定性",
      statusLabel: "语言模型生成",
      summary: "模型仅负责生成启发式讲解与追问。",
      facts: [{ label: "模型运行时", value: "deepseek / deepseek-chat" }],
    },
    {
      id: "state-machine",
      stepNumber: 2,
      title: "意图识别与状态机门禁",
      boundary: "deterministic",
      boundaryLabel: "确定性代码",
      statusLabel: "推进至 practice",
      summary: "StatefulTutor 独占阶段转移。",
      facts: [{ label: "阶段流转", value: "explain → practice" }],
    },
    {
      id: "verification",
      stepNumber: 3,
      title: "确定性判题与符号验算",
      boundary: "deterministic",
      boundaryLabel: "确定性代码",
      statusLabel: "程序已裁决",
      summary: "受限 AST + SymPy 核验等价性。",
      facts: [{ label: "判题器版本", value: "answer-evaluator-v5" }],
    },
    {
      id: "evidence",
      stepNumber: 4,
      title: "证据入库与掌握度边界",
      boundary: "storage",
      boundaryLabel: "PostgreSQL 事实",
      statusLabel: "等待变式验证",
      summary: "自由对话绝不直接写入 mastered。",
      facts: [{ label: "掌握度写权限", value: "锁死（须过变式验证）" }],
    },
  ],
  toolEvents: [
    {
      eventId: "ev-1",
      toolName: "request_variation",
      decision: "allowed",
      executionStatus: "shadow",
      reason: "stage=practice",
      policyVersion: "tool-policy-v1",
    },
  ],
};

describe("GuardrailInspector", () => {
  it("renders collapsed by default and reveals four guardrail stages plus shadow tool audit when expanded", () => {
    const onExpand = vi.fn();
    const { container } = render(<GuardrailInspector trace={SAMPLE_TRACE} onExpand={onExpand} />);

    const details = container.querySelector("details") as HTMLDetailsElement;
    expect(details).toBeTruthy();
    expect(details.open).toBe(false);
    expect(screen.getByText("AI 护栏透视")).toBeTruthy();
    expect(screen.getByText("modelMayOverride=false")).toBeTruthy();

    details.open = true;
    fireEvent(details, new Event("toggle"));

    expect(onExpand).toHaveBeenCalledTimes(1);
    expect(screen.getByText("模型生成与表达")).toBeTruthy();
    expect(screen.getByText("意图识别与状态机门禁")).toBeTruthy();
    expect(screen.getByText("确定性判题与符号验算")).toBeTruthy();
    expect(screen.getByText("证据入库与掌握度边界")).toBeTruthy();
    expect(screen.getByText("request_variation")).toBeTruthy();
  });
});
