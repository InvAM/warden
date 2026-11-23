import { Children, Fragment, isValidElement, type ChangeEvent, type ReactNode } from "react";
import { Select as SelectPrimitive } from "radix-ui";
import { ChevronDown } from "lucide-react";
import { cn } from "../../lib/cn";
import { SelectContent, SelectItem } from "./select";

type Option = { value: string; label: ReactNode; disabled?: boolean };
type Group = { label?: string; options: Option[] };

/** Radix forbids "" as an item value; callers use "" for "none/all", so it travels as this token. */
const EMPTY = "__empty__";
const encode = (v: string) => (v === "" ? EMPTY : v);
const decode = (v: string) => (v === EMPTY ? "" : v);

function textOf(node: ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement(node)) return textOf((node.props as { children?: ReactNode }).children);
  return "";
}

/** Reads <option>/<optgroup> children (arrays and fragments included) into ordered groups. */
function collect(children: ReactNode, groups: Group[], into?: Group) {
  Children.forEach(children, (child) => {
    if (!isValidElement(child)) return;
    const props = child.props as { children?: ReactNode; value?: string | number; label?: string; disabled?: boolean };
    if (child.type === Fragment) {
      collect(props.children, groups, into);
    } else if (child.type === "optgroup") {
      const group: Group = { label: props.label, options: [] };
      groups.push(group);
      collect(props.children, groups, group);
    } else if (child.type === "option") {
      let target = into;
      if (!target) {
        const last = groups[groups.length - 1];
        target = last && last.label === undefined ? last : { options: [] };
        if (target !== last) groups.push(target);
      }
      target.options.push({
        value: String(props.value ?? textOf(props.children)),
        label: props.children,
        disabled: props.disabled,
      });
    }
  });
}

/**
 * Drop-in for the old <select> wrapper, now a shadcn/Radix Select: same props (value, onChange(e) with
 * e.target.value, <option>/<optgroup> children, name/required for forms), but the open list is styled.
 */
export function NativeSelect({
  id,
  name,
  value,
  defaultValue,
  onChange,
  disabled,
  required,
  className,
  size = "default",
  placeholder,
  title,
  children,
  "aria-label": ariaLabel,
  "aria-describedby": ariaDescribedBy,
  "aria-invalid": ariaInvalid,
}: {
  id?: string;
  name?: string;
  value?: string | number;
  defaultValue?: string | number;
  onChange?: (e: ChangeEvent<HTMLSelectElement>) => void;
  disabled?: boolean;
  required?: boolean;
  className?: string;
  size?: "default" | "sm";
  placeholder?: string;
  title?: string;
  children?: ReactNode;
  "aria-label"?: string;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean | "true" | "false";
}) {
  const groups: Group[] = [];
  collect(children, groups);
  // A required select whose "" option is a prompt ("Elegir…"): show it as the placeholder instead of an
  // item, and keep the value really empty so the browser's required check still blocks the submit.
  let prompt = placeholder;
  if (required) {
    for (const g of groups) {
      const i = g.options.findIndex((o) => o.value === "");
      if (i >= 0) {
        prompt ??= textOf(g.options[i].label);
        g.options.splice(i, 1);
      }
    }
  }
  const toRoot = (v: string | number | undefined) =>
    v === undefined ? undefined : required && String(v) === "" ? "" : encode(String(v));
  const emit = (raw: string) => {
    const v = decode(raw);
    const target = { value: v, name: name ?? "" };
    onChange?.({ target, currentTarget: target } as unknown as ChangeEvent<HTMLSelectElement>);
  };
  return (
    <SelectPrimitive.Root
      name={name}
      required={required}
      disabled={disabled}
      value={toRoot(value)}
      defaultValue={toRoot(defaultValue)}
      onValueChange={emit}
    >
      <SelectPrimitive.Trigger
        id={id}
        title={title}
        aria-label={ariaLabel}
        aria-describedby={ariaDescribedBy}
        aria-invalid={ariaInvalid}
        data-slot="native-select"
        data-size={size}
        className={cn(
          "native-select flex min-w-0 cursor-pointer items-center justify-between gap-2 whitespace-nowrap rounded-md border border-input bg-card pl-3 pr-2.5 text-left text-sm text-foreground outline-none transition-[border-color,box-shadow] hover:bg-muted/60 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/25 disabled:cursor-not-allowed disabled:opacity-50 data-[placeholder]:text-faint data-[state=open]:border-ring [&>span]:truncate",
          size === "sm" ? "h-8 pl-2.5 pr-2 text-[13px]" : "h-9",
          className,
        )}
      >
        <SelectPrimitive.Value placeholder={prompt} />
        <SelectPrimitive.Icon asChild>
          <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectContent className="max-h-80">
        {groups.map((g, gi) =>
          g.label === undefined ? (
            g.options.map((o) => (
              <SelectItem key={`${gi}:${o.value}`} value={encode(o.value)} disabled={o.disabled}>
                {o.label}
              </SelectItem>
            ))
          ) : (
            <SelectPrimitive.Group key={`${gi}:${g.label}`}>
              <SelectPrimitive.Label className="px-2 pb-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                {g.label}
              </SelectPrimitive.Label>
              {g.options.map((o) => (
                <SelectItem key={`${gi}:${o.value}`} value={encode(o.value)} disabled={o.disabled}>
                  {o.label}
                </SelectItem>
              ))}
            </SelectPrimitive.Group>
          ),
        )}
      </SelectContent>
    </SelectPrimitive.Root>
  );
}
