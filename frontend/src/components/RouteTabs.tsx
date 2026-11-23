import { NavLink } from "react-router-dom";
import { cn } from "../lib/cn";
import { useEdgeFade } from "../lib/hooks";
import { Icon, type IconName } from "./Icon";

export interface RouteTab {
  to: string;
  label: string;
  icon?: IconName;
  end?: boolean;
}

/** Tabs where each tab is its own page (a link). Same look as the in-page Tabs (components/ui/tabs). */
export function RouteTabs({ items, label, className }: { items: RouteTab[]; label: string; className?: string }) {
  const strip = useEdgeFade<HTMLElement>();
  return (
    <nav
      ref={strip}
      aria-label={label}
      className={cn(
        "mb-6 flex w-full items-center gap-1 overflow-x-auto border-b border-border [scrollbar-width:none] [&::-webkit-scrollbar]:hidden",
        className,
      )}
    >
      {items.map((item) => (
        <NavLink
          key={item.to}
          to={item.to}
          end={item.end}
          className={({ isActive }) =>
            cn(
              "relative -mb-px inline-flex h-10 shrink-0 items-center gap-2 whitespace-nowrap border-b-2 px-3 text-sm font-medium no-underline transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60",
              isActive ? "border-[var(--accent)] text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )
          }
        >
          {item.icon && <Icon name={item.icon} size={16} />}
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}
