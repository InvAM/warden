import { useEffect, useState } from "react";
import type { FrameLinkProps } from "../../features";
import { resolveFrameLink, type FrameLink, type ProviderKey } from "./api";

const GITHUB_MARK =
  "M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 8c0-4.42-3.58-8-8-8Z";

export const PROVIDER_NAME: Record<ProviderKey, string> = { github: "GitHub", jira: "Jira" };

/** Monochrome provider marks (they inherit `currentColor`). */
export function ProviderIcon({ provider, size = 16 }: { provider: ProviderKey | "slack"; size?: number }) {
  if (provider === "github") {
    return (
      <svg width={size} height={size} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true" focusable="false">
        <path d={GITHUB_MARK} />
      </svg>
    );
  }
  if (provider === "jira") {
    return (
      <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" focusable="false">
        <path d="M22.2 11.3 12.7 1.8 11.8 1 4.6 8.2 1.8 11a1.3 1.3 0 0 0 0 1.8l6.5 6.5 3.5 3.5 7.2-7.2.1-.1 3.1-3.1a1.3 1.3 0 0 0 0-1.8Zm-10.4 3.9-3.3-3.3 3.3-3.3 3.3 3.3-3.3 3.3Z" />
      </svg>
    );
  }
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" aria-hidden="true" focusable="false">
      <path d="M9.5 3.5v7M14.5 13.5v7M3.5 14.5h7M13.5 9.5h7M9.5 3.5a2 2 0 1 0-2 2h2M14.5 20.5a2 2 0 1 0 2-2h-2M3.5 14.5a2 2 0 1 0 2 2v-2M20.5 9.5a2 2 0 1 0-2-2v2" />
    </svg>
  );
}

/** "Abrir en GitHub" next to a stack frame, when a code mapping matches it. */
export function SourceFrameLink({ org, project, frame }: FrameLinkProps) {
  const [link, setLink] = useState<FrameLink | null>(null);
  useEffect(() => {
    setLink(null);
    if (frame.inApp === false) return;
    let alive = true;
    resolveFrameLink(org.slug, project.slug, frame).then((l) => alive && setLink(l));
    return () => {
      alive = false;
    };
  }, [org.slug, project.slug, frame]);
  if (!link) return null;
  return (
    <a
      className="frame-source-link"
      href={link.url}
      target="_blank"
      rel="noreferrer noopener"
      title={`${link.repository} · ${link.path} (${link.branch})`}
    >
      <ProviderIcon provider="github" size={13} />
      <span>Abrir en GitHub</span>
    </a>
  );
}

export function ExternalStatus({ closed, status, provider }: { closed: boolean; status: string | null; provider: ProviderKey }) {
  const label = provider === "github" ? (closed ? "Cerrado" : status ? "Abierto" : "—") : status || (closed ? "Hecho" : "—");
  return <span className={`ext-status${closed ? " is-closed" : " is-open"}`}>{label}</span>;
}
