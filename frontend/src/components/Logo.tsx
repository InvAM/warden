import { useId } from "react";

/** The Warden watchtower mark (brand/icon.svg), inlined so it scales crisply. */
export function LogoMark({ size = 32, title }: { size?: number; title?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 512 512"
      role={title ? "img" : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      className="logo-mark"
    >
      <defs>
        <linearGradient id={`beam-${id}`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#00C26F" stopOpacity="0.95" />
          <stop offset="1" stopColor="#00C26F" stopOpacity="0" />
        </linearGradient>
        <clipPath id={`tile-${id}`}>
          <rect width="512" height="512" rx="112" />
        </clipPath>
      </defs>
      <g clipPath={`url(#tile-${id})`}>
        <rect width="512" height="512" fill="#0A0A0A" />
        <path d="M300 168 L512 70 L512 290 Z" fill={`url(#beam-${id})`} />
        <path d="M150 150 L256 92 L362 150 Z" fill="#FAFAFA" />
        <rect x="166" y="150" width="180" height="92" fill="#FAFAFA" />
        <rect x="190" y="172" width="132" height="44" rx="6" fill="#0A0A0A" />
        <circle cx="300" cy="194" r="16" fill="#00C26F" />
        <rect x="146" y="242" width="220" height="20" fill="#FAFAFA" />
        <g stroke="#FAFAFA" strokeWidth="18" strokeLinecap="round" fill="none">
          <path d="M186 262 L150 452" />
          <path d="M326 262 L362 452" />
          <path d="M181 300 L331 300" />
          <path d="M172 360 L340 360" />
          <path d="M181 300 L340 360 M331 300 L172 360" />
          <path d="M172 360 L351 420 M340 360 L161 420" />
        </g>
        <rect x="96" y="446" width="320" height="14" rx="7" fill="#FAFAFA" opacity="0.35" />
      </g>
    </svg>
  );
}

export function Wordmark({ compact = false }: { compact?: boolean }) {
  return (
    <span className="wordmark">
      <LogoMark size={compact ? 26 : 30} />
      <span className="wordmark-text">
        <span className="wordmark-name">Warden</span>
        {!compact && <span className="wordmark-by">by Pattern</span>}
      </span>
    </span>
  );
}
