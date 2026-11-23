import { useEffect, useState } from "react";

const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

export function toDate(value: string | number | null | undefined): Date | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") return new Date(value < 1e12 ? value * 1000 : value);
  if (/^\d+(\.\d+)?$/.test(value)) return toDate(Number(value));
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** Spanish relative time: "hace 5 min", "hace 3 h", "hace 2 días". */
export function relativeTime(value: string | number | null | undefined, now = Date.now()): string {
  const d = toDate(value);
  if (!d) return "—";
  const diff = now - d.getTime();
  if (diff < 0) {
    const ahead = -diff;
    if (ahead < MIN) return "justo ahora";
    if (ahead < HOUR) return `en ${Math.round(ahead / MIN)} min`;
    return `en ${Math.round(ahead / HOUR)} h`;
  }
  if (diff < 45_000) return "justo ahora";
  if (diff < HOUR) return `hace ${Math.max(1, Math.round(diff / MIN))} min`;
  if (diff < DAY) return `hace ${Math.round(diff / HOUR)} h`;
  const days = Math.floor(diff / DAY);
  if (days < 30) return `hace ${plural(days, "día", "días")}`;
  const months = Math.floor(days / 30.44);
  if (months < 12) return `hace ${plural(Math.max(1, months), "mes", "meses")}`;
  return `hace ${plural(Math.floor(days / 365.25), "año", "años")}`;
}

const absFmt = new Intl.DateTimeFormat("es-PE", { dateStyle: "medium", timeStyle: "medium" });
const shortFmt = new Intl.DateTimeFormat("es-PE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("es-PE", { day: "numeric", month: "short" });
const hourFmt = new Intl.DateTimeFormat("es-PE", { hour: "2-digit", minute: "2-digit", hour12: false });
const clockFmt = new Intl.DateTimeFormat("es-PE", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

export function absoluteTime(value: string | number | null | undefined): string {
  const d = toDate(value);
  return d ? absFmt.format(d) : "—";
}
export function shortDateTime(value: string | number | null | undefined): string {
  const d = toDate(value);
  return d ? shortFmt.format(d) : "—";
}
export function formatDay(d: Date): string {
  return dayFmt.format(d);
}
export function formatHour(d: Date): string {
  return hourFmt.format(d);
}
export function clockTime(value: string | number | null | undefined): string {
  const d = toDate(value);
  if (!d) return "—";
  return `${clockFmt.format(d)}.${String(d.getMilliseconds()).padStart(3, "0")}`;
}

/** Bucket start times for an hourly series whose last bucket is the current hour. */
export function hourlyBuckets(n: number, now = new Date()): Date[] {
  const base = new Date(now);
  base.setMinutes(0, 0, 0);
  return Array.from({ length: n }, (_, i) => new Date(base.getTime() - (n - 1 - i) * HOUR));
}
/** Bucket start dates for a daily series whose last bucket is today. */
export function dailyBuckets(n: number, now = new Date()): Date[] {
  const base = new Date(now);
  base.setHours(0, 0, 0, 0);
  return Array.from({ length: n }, (_, i) => new Date(base.getTime() - (n - 1 - i) * DAY));
}

const listeners = new Set<() => void>();
let timer: number | undefined;

/** Re-renders the caller every 30 s so relative times stay fresh. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const fn = () => setNow(Date.now());
    listeners.add(fn);
    if (timer === undefined) {
      timer = window.setInterval(() => listeners.forEach((l) => l()), 30_000);
    }
    return () => {
      listeners.delete(fn);
      if (listeners.size === 0 && timer !== undefined) {
        window.clearInterval(timer);
        timer = undefined;
      }
    };
  }, []);
  return now;
}
