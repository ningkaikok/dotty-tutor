import { createElement, memo, useMemo, type ReactNode } from "react";
import katex from "katex";
import "katex/dist/katex.min.css";
import { tokenizeRichText } from "./richTextParser";

interface MathTextProps {
  text: string;
  className?: string;
  block?: boolean;
}

// Bound module-level cache so long sessions across many books stay memory-safe
// while avoiding repeated KaTeX + DOMParser + React tree construction on re-renders.
const MAX_KATEX_CACHE_SIZE = 500;
const katexNodeCache = new Map<string, ReactNode>();

/** Render the current text contract: ordinary text plus explicit `$...$` math. */
const MathText = memo(function MathText({ text, className, block = false }: MathTextProps) {
  const Tag = block ? "h2" : "span";
  const fragments = useMemo(() => tokenizeRichText(text), [text]);

  return (
    <Tag className={className}>
      {fragments.map((fragment, index) => {
        if (fragment.kind === "text") return <span key={index}>{fragment.value}</span>;
        return <span key={index} className={fragment.display ? "math-display" : "math-inline"}>{renderKatex(fragment.value, Boolean(fragment.display))}</span>;
      })}
    </Tag>
  );
});

export default MathText;

function renderKatex(expression: string, displayMode: boolean): ReactNode {
  const cacheKey = `${displayMode ? "1" : "0"}:${expression}`;
  const cached = katexNodeCache.get(cacheKey);
  if (cached !== undefined) {
    return cached;
  }
  const html = katex.renderToString(expression, {
    displayMode,
    throwOnError: false,
    strict: "ignore",
    trust: false,
  });
  // KaTeX returns a fixed, locally generated DOM tree. Convert that tree to React
  // elements instead of accepting arbitrary HTML from lesson/tutor text.
  if (typeof DOMParser === "undefined") return expression;
  const parsed = new DOMParser().parseFromString(`<span>${html}</span>`, "text/html");
  const root = parsed.body.firstElementChild;
  const rendered: ReactNode = root
    ? Array.from(root.childNodes).map((node, index) => nodeToReact(node, index))
    : expression;
  if (katexNodeCache.size >= MAX_KATEX_CACHE_SIZE) {
    const oldestKey = katexNodeCache.keys().next().value;
    if (oldestKey !== undefined) {
      katexNodeCache.delete(oldestKey);
    }
  }
  katexNodeCache.set(cacheKey, rendered);
  return rendered;
}

function nodeToReact(node: ChildNode, key: number): ReactNode {
  if (node.nodeType === 3) return node.textContent;
  if (node.nodeType !== 1) return null;
  const element = node as Element;
  const props: Record<string, unknown> = { key };
  for (const attribute of Array.from(element.attributes)) {
    if (attribute.name === "class") props.className = attribute.value;
    else if (attribute.name === "style") props.style = parseStyle(attribute.value);
    else props[attribute.name] = attribute.value;
  }
  return createElement(
    element.tagName.toLowerCase(),
    props,
    ...Array.from(element.childNodes).map((child, index) => nodeToReact(child, index)),
  );
}

function parseStyle(value: string): Record<string, string> {
  return Object.fromEntries(value.split(";").flatMap((declaration) => {
    const [property, ...rest] = declaration.split(":");
    if (!property || !rest.length) return [];
    const camel = property.trim().replace(/-([a-z])/g, (_match, letter: string) => letter.toUpperCase());
    return [[camel, rest.join(":").trim()]];
  }));
}
