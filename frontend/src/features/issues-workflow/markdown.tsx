import { Fragment, type ReactNode } from "react";

/**
 * Minimal, safe markdown for comments: line breaks, `inline code`, ```code blocks```, [text](https://url)
 * and bare http(s) URLs. Builds React elements (never HTML strings), so user text cannot inject markup.
 */
const INLINE = /(`[^`\n]+`)|\[([^\]\n]{1,200})\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;

function safeUrl(url: string): string | null {
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
  } catch {
    return null;
  }
}

function link(href: string, label: string, key: string): ReactNode {
  const url = safeUrl(href);
  if (!url) return label;
  return (
    <a key={key} href={url} target="_blank" rel="noopener noreferrer nofollow" className="link">
      {label}
    </a>
  );
}

export function renderInline(line: string, keyPrefix = ""): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of line.matchAll(INLINE)) {
    const at = m.index ?? 0;
    if (at > last) out.push(line.slice(last, at));
    const key = `${keyPrefix}-${i++}`;
    if (m[1]) out.push(<code key={key} className="wf-code">{m[1].slice(1, -1)}</code>);
    else if (m[2] && m[3]) out.push(link(m[3], m[2], key));
    else if (m[4]) out.push(link(m[4], m[4], key));
    last = at + m[0].length;
  }
  if (last < line.length) out.push(line.slice(last));
  return out;
}

export function Markdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  const parts = text.split(/```/);
  parts.forEach((part, idx) => {
    if (idx % 2 === 1 && idx < parts.length - 1) {
      blocks.push(
        <pre key={`b${idx}`} className="wf-pre">
          <code>{part.replace(/^\w*\n/, "").replace(/\n$/, "")}</code>
        </pre>,
      );
      return;
    }
    const raw = idx % 2 === 1 ? "```" + part : part; // unmatched fence: keep it literal
    const lines = raw.replace(/^\n+|\n+$/g, "").split("\n");
    if (lines.length === 1 && !lines[0]) return;
    blocks.push(
      <p key={`p${idx}`} className="wf-p">
        {lines.map((line, n) => (
          <Fragment key={n}>
            {n > 0 && <br />}
            {renderInline(line, `${idx}-${n}`)}
          </Fragment>
        ))}
      </p>,
    );
  });
  return <div className="wf-markdown">{blocks}</div>;
}
