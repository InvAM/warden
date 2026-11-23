import { useId, useState, type ReactNode } from "react";
import { cn } from "../lib/cn";
import { Icon, type IconName } from "./Icon";
import { Button } from "./ui/button";

/**
 * Secondary controls (filters, pickers) that fold behind one button on phones and are always visible
 * from the `sm` breakpoint up. `className` styles the content wrapper (it gets `flex` when shown).
 */
export function MobileFold({
  label = "Filtros",
  icon = "sliders",
  count = 0,
  className,
  children,
}: {
  label?: string;
  icon?: IconName;
  /** Active filters, shown as a badge on the button. */
  count?: number;
  className?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <Button
        type="button"
        variant="outline" size="sm" className="self-start sm:hidden"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name={icon} size={14} /> {label}
        {count > 0 && <span className="tab-count">{count}</span>}
        <Icon name="chevronDown" size={14} className={cn("transition-transform", open && "rotate-180")} />
      </Button>
      <div id={id} className={cn(className, open ? "flex" : "hidden", "sm:flex")}>
        {children}
      </div>
    </>
  );
}
