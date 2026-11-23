import type { ReactNode } from "react";
import { useLocation, useParams } from "react-router-dom";
import { cn } from "../lib/cn";
import { usePublishCrumbs, type Crumb } from "./crumbs";
import { navEntryFor } from "./nav";

/**
 * Page anatomy, the same everywhere: title, one plain line that says what the page is for, and the
 * page's actions on the right. The trail (`crumbs`) is shown in the shell's top bar, not here.
 * When a page gives neither `description` nor its own intro (children), the nav entry's description is used.
 */
export function PageHeader({
  title,
  crumbs,
  actions,
  description,
  children,
  className,
}: {
  title: ReactNode;
  crumbs?: Crumb[];
  actions?: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  usePublishCrumbs(crumbs);
  const location = useLocation();
  const params = useParams();
  // Pages that bring their own intro (children) keep it; the nav description is only a fallback.
  const fallback =
    description === undefined && !children && params.org
      ? navEntryFor(location.pathname, params.org, params.project)?.description
      : undefined;
  const desc = description ?? fallback;

  return (
    <header className={cn("page-header mb-6 flex flex-col gap-3", className)}>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between sm:gap-6">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="page-title m-0 content-center font-display text-[22px] font-semibold leading-tight tracking-[-0.02em] text-foreground sm:min-h-9 sm:text-2xl [overflow-wrap:anywhere]">
            {title}
          </h1>
          {desc && <p className="max-w-[68ch] text-sm leading-relaxed text-muted-foreground">{desc}</p>}
        </div>
        {actions && <div className="page-actions flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </header>
  );
}
