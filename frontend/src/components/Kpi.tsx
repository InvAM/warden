import type { ReactNode } from "react";
import { cn } from "../lib/cn";

/** Row of headline numbers at the top of a page. Wraps to two columns on phones. */
export function KpiRow({ children, className }: { children: ReactNode; className?: string }) {
  return <dl className={cn("mb-5 grid grid-cols-2 gap-3 max-sm:[&>*:last-child:nth-child(odd)]:col-span-2 sm:grid-cols-[repeat(auto-fit,minmax(150px,1fr))]", className)}>{children}</dl>;
}

export function Kpi({
  label,
  value,
  hint,
  tone,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  /** "bad" colors the value (failures, critical alerts); "good" marks an all-clear. */
  tone?: "bad" | "warn" | "good";
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1 rounded-xl border border-border bg-card px-4 py-3">
      <dt className="truncate text-[12.5px] text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          "m-0 font-display text-[22px] font-semibold leading-tight tabular-nums",
          tone === "bad" && "text-destructive",
          tone === "warn" && "text-warn",
          tone === "good" && "text-brand-text",
        )}
      >
        {value}
      </dd>
      {hint && <dd className="m-0 truncate text-xs text-muted-foreground">{hint}</dd>}
    </div>
  );
}
