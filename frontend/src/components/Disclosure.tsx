import { useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { Icon, type IconName } from "./Icon";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./ui/collapsible";

/**
 * Secondary content behind one row you can open: setup guides, help, raw JSON, advanced options.
 * `variant="card"` draws its own border (stand-alone); `"plain"` sits inside an existing panel.
 */
export function Disclosure({
  title,
  hint,
  icon = "info",
  defaultOpen = false,
  open: openProp,
  onOpenChange,
  variant = "card",
  className,
  children,
}: {
  title: ReactNode;
  /** One line under the title, visible while closed. */
  hint?: ReactNode;
  icon?: IconName;
  defaultOpen?: boolean;
  /** Controlled mode (optional), e.g. to open the section when a field inside it is invalid. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  variant?: "card" | "plain";
  className?: string;
  children: ReactNode;
}) {
  const [ownOpen, setOwnOpen] = useState(defaultOpen);
  const open = openProp ?? ownOpen;
  const setOpen = (v: boolean) => {
    setOwnOpen(v);
    onOpenChange?.(v);
  };
  return (
    <Collapsible
      open={open}
      onOpenChange={setOpen}
      className={cn(variant === "card" && "rounded-xl border border-border bg-card", className)}
    >
      <CollapsibleTrigger
        className={cn(
          "group flex w-full items-center gap-3 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60",
          variant === "card" ? "rounded-xl px-4 py-3 hover:bg-muted/50" : "rounded-md py-2",
        )}
      >
        <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-muted text-subtle">
          <Icon name={icon} size={16} />
        </span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="text-sm font-medium text-foreground">{title}</span>
          {hint && <span className="text-[13px] text-muted-foreground">{hint}</span>}
        </span>
        <Icon name="chevronDown" size={16} className="shrink-0 text-muted-foreground transition-transform duration-200 group-data-[state=open]:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent className="overflow-hidden data-[state=closed]:animate-collapsible-up data-[state=open]:animate-collapsible-down">
        <div className={cn("flex min-w-0 flex-col gap-3", variant === "card" ? "border-t border-border px-4 py-4" : "pt-2")}>{children}</div>
      </CollapsibleContent>
    </Collapsible>
  );
}
