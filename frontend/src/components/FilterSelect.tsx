import { Select as SelectPrimitive } from "radix-ui";
import { cn } from "../lib/cn";
import { Icon, type IconName } from "./Icon";
import { SelectContent, SelectItem } from "./ui/select";

export type FilterOption = { id: string; label: string };
export type FilterGroup = { label: string; options: FilterOption[] };

/** Radix forbids "" as an item value; "" means "no filter" in every caller, so it travels as this token. */
const EMPTY = "__all__";

/**
 * Compact filter: icon + a shadcn/Radix Select inside one bordered pill. The pill darkens when a value is
 * set (except for sort pickers). Used by the issues, feedback, replays and audit toolbars.
 */
export function FilterSelect({
  id,
  label,
  value,
  onChange,
  options,
  groups,
  icon = "filter",
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  /** Flat options; an option with id "" is the "all" choice. */
  options?: FilterOption[];
  /** Grouped options, rendered after `options` (e.g. the "all" choice first, then groups). */
  groups?: FilterGroup[];
  icon?: IconName;
}) {
  const active = !!value && icon === "filter";
  const all = [...(options ?? []), ...(groups ?? []).flatMap((g) => g.options)];
  const current = all.find((o) => o.id === value);
  return (
    <SelectPrimitive.Root value={value || EMPTY} onValueChange={(v) => onChange(v === EMPTY ? "" : v)}>
      <SelectPrimitive.Trigger
        id={id}
        aria-label={label}
        className={cn(
          "inline-flex h-9 min-w-0 cursor-pointer items-center gap-1.5 rounded-md border border-input bg-card pl-2.5 pr-2 text-[13px] text-muted-foreground outline-none transition-colors hover:bg-muted focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/25 data-[state=open]:border-ring max-sm:w-full",
          active && "border-foreground text-foreground",
        )}
      >
        <Icon name={icon} size={14} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate text-left text-foreground sm:max-w-[190px]">
          <SelectPrimitive.Value>{current?.label ?? label}</SelectPrimitive.Value>
        </span>
        <SelectPrimitive.Icon asChild>
          <Icon name="chevronDown" size={14} className="shrink-0" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectContent align="start" className="max-h-80 min-w-[12rem]">
        {options?.map((o) => (
          <SelectItem key={o.id || EMPTY} value={o.id || EMPTY}>
            {o.label}
          </SelectItem>
        ))}
        {groups?.map((g) => (
          <SelectPrimitive.Group key={g.label}>
            <SelectPrimitive.Label className="px-2 pb-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              {g.label}
            </SelectPrimitive.Label>
            {g.options.map((o) => (
              <SelectItem key={o.id} value={o.id}>
                {o.label}
              </SelectItem>
            ))}
          </SelectPrimitive.Group>
        ))}
      </SelectContent>
    </SelectPrimitive.Root>
  );
}
