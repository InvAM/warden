import type { ReactNode } from "react";
import { cn } from "../lib/cn";

/**
 * Phone version of a table row: the title line, an optional subtitle, then label/value pairs that wrap.
 * Pages render `<DataCardList>` with `sm:hidden` next to their table (`hidden sm:block`).
 */
export function DataCardList({ children, label, className }: { children: ReactNode; label: string; className?: string }) {
  return (
    <ul aria-label={label} className={cn("flex flex-col divide-y divide-border sm:hidden", className)}>
      {children}
    </ul>
  );
}

export function DataCard({
  title,
  subtitle,
  aside,
  fields,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  /** Right-aligned status (badge, state text). */
  aside?: ReactNode;
  fields: [label: string, value: ReactNode][];
}) {
  return (
    <li className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0">
      <div className="flex min-w-0 items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="min-w-0 break-words font-medium">{title}</span>
          {subtitle && <span className="min-w-0 text-[13px] text-muted-foreground">{subtitle}</span>}
        </div>
        {aside && <span className="shrink-0 text-[13px]">{aside}</span>}
      </div>
      {fields.length > 0 && (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[13px]">
          {fields.map(([label, value]) => (
            <div key={label} className="flex min-w-0 flex-col">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="m-0 min-w-0 truncate tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </li>
  );
}
