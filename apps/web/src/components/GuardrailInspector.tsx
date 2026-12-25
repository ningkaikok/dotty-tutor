import type { SyntheticEvent } from "react";
import type { GuardrailTraceView } from "./guardrailInspectorView";

interface GuardrailInspectorProps {
  trace: GuardrailTraceView;
  loadingTools?: boolean;
  onExpand?: () => void;
}

/**
 * 可展开的 AI 护栏透视面板：把“非确定性模型生成 → 确定性状态机/判题 → 持久化证据”
 * 的真实服务端执行边界直接可视化给访客与工程师，默认折叠不干扰学习流。
 */
export function GuardrailInspector({ trace, loadingTools = false, onExpand }: GuardrailInspectorProps) {
  const handleToggle = (event: SyntheticEvent<HTMLDetailsElement>) => {
    if (event.currentTarget.open) {
      onExpand?.();
    }
  };

  return (
    <details className="guardrail-inspector" onToggle={handleToggle}>
      <summary className="guardrail-inspector-summary">
        <span className="guardrail-inspector-title">AI 护栏透视</span>
        <span className="guardrail-inspector-badges" aria-label="护栏状态摘要">
          {trace.summaryBadges.map((badge) => (
            <span key={badge} className="guardrail-badge">{badge}</span>
          ))}
        </span>
      </summary>

      <div className="guardrail-inspector-body">
        <p className="guardrail-inspector-lead">
          <strong>{trace.headline}</strong>：模型只负责解释与引导，判题、阶段推进与掌握度写入均由确定性代码与服务端证据裁决。
        </p>

        <ol className="guardrail-steps" aria-label="AI 护栏执行步骤">
          {trace.steps.map((step) => (
            <li key={step.id} className={`guardrail-step boundary-${step.boundary}`}>
              <div className="guardrail-step-head">
                <span className="guardrail-step-index">{step.stepNumber}</span>
                <strong>{step.title}</strong>
                <span className={`guardrail-boundary-pill ${step.boundary}`}>{step.boundaryLabel}</span>
              </div>
              <p className="guardrail-step-summary">{step.summary}</p>
              <dl className="guardrail-fact-list">
                {step.facts.map((fact) => (
                  <div key={`${step.id}-${fact.label}`} className="guardrail-fact-row">
                    <dt>{fact.label}</dt>
                    <dd>{fact.value}</dd>
                  </div>
                ))}
              </dl>
            </li>
          ))}
        </ol>

        {(loadingTools || trace.toolEvents.length > 0) && (
          <div className="guardrail-tools">
            <span className="guardrail-tools-heading">服务端工具策略审计（Shadow Gate）</span>
            {loadingTools && <p className="guardrail-tools-loading">正在读取线程工具审计记录…</p>}
            {trace.toolEvents.length > 0 && (
              <ul className="guardrail-tool-list">
                {trace.toolEvents.map((event) => (
                  <li key={event.eventId}>
                    <code>{event.toolName}</code>
                    <span className={`guardrail-tool-decision ${event.decision}`}>{event.decision} / {event.executionStatus}</span>
                    {event.reason && <small>{event.reason}</small>}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </details>
  );
}
