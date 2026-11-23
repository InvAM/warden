import type { KeyboardEvent, ReactNode, Ref } from "react";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "./ui/dropdown-menu";

export interface MenuItem {
  key: string;
  label: ReactNode;
  icon?: ReactNode;
  onSelect?: () => void;
  href?: string;
  danger?: boolean;
  disabled?: boolean;
  checked?: boolean;
  /** Renders a separator before this item. */
  separator?: boolean;
  hint?: ReactNode;
}

/** Spread onto the trigger element. Radix supplies the real handlers and ARIA state through `asChild`. */
interface TriggerProps {
  ref?: Ref<HTMLButtonElement>;
  "aria-haspopup"?: "menu";
  "aria-expanded"?: boolean;
  "aria-controls"?: string;
  onClick?: () => void;
  onKeyDown?: (e: KeyboardEvent) => void;
}

interface MenuProps {
  trigger: (props: TriggerProps) => ReactNode;
  items: MenuItem[];
  header?: ReactNode;
  align?: "start" | "end";
  placement?: "below" | "above";
  className?: string;
  label: string;
}

/**
 * Dropdown menu on Radix: focus management, typeahead and collision handling, rendered in a portal so a
 * scrolling container never clips it. Keeps the original render-prop API for the trigger.
 */
export function Menu({ trigger, items, header, align = "start", placement = "below", className, label }: MenuProps) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild className={className}>
        {trigger({})}
      </DropdownMenuTrigger>
      <DropdownMenuContent align={align} side={placement === "above" ? "top" : "bottom"} aria-label={label} className="min-w-[13rem]">
        {header && (
          <>
            <DropdownMenuLabel className="font-normal">{header}</DropdownMenuLabel>
            <DropdownMenuSeparator />
          </>
        )}
        {items.map((item) => {
          const body = (
            <>
              {item.icon && <span className="inline-flex shrink-0">{item.icon}</span>}
              <span className="min-w-0 flex-1 truncate">{item.label}</span>
              {item.hint && <span className="ml-2 text-xs text-muted-foreground">{item.hint}</span>}
            </>
          );
          const onSelect = () => {
            if (item.onSelect) item.onSelect();
            else if (item.href) window.location.assign(item.href);
          };
          return (
            <div key={item.key} role="none" className="contents">
              {item.separator && <DropdownMenuSeparator />}
              {item.checked === undefined ? (
                <DropdownMenuItem disabled={item.disabled} variant={item.danger ? "destructive" : "default"} onSelect={onSelect}>
                  {body}
                </DropdownMenuItem>
              ) : (
                <DropdownMenuCheckboxItem disabled={item.disabled} checked={item.checked} onSelect={onSelect}>
                  {body}
                </DropdownMenuCheckboxItem>
              )}
            </div>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
