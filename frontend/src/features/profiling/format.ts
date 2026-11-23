/** Duration in ms -> "0.42 ms", "38 ms", "1.24 s". */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "—";
  if (ms === 0) return "0 ms";
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 10) return `${ms.toFixed(1)} ms`;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(2)} s`;
  return `${(ms / 60_000).toFixed(1)} min`;
}

export const formatNs = (ns: number) => formatMs(ns / 1e6);

export function formatPercent(part: number, total: number): string {
  if (!total) return "—";
  const p = (part / total) * 100;
  return p >= 10 ? `${Math.round(p)} %` : `${p.toFixed(1)} %`;
}

export function formatChange(change: number | null): string {
  if (change === null) return "—";
  const p = change * 100;
  return `${p > 0 ? "+" : ""}${Math.abs(p) >= 10 ? Math.round(p) : p.toFixed(1)} %`;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} kB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export const shortId = (id: string | null | undefined) => (id ? id.slice(0, 8) : "—");

/** Small stable hash for color variations. */
export function hashString(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return Math.abs(h);
}

export const CONTINUOUS_LABEL = "Perfilado continuo";
