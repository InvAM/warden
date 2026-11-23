import type { ChangeEvent, ComponentProps } from "react";
import { Checkbox as CheckboxPrimitive } from "radix-ui";
import { Check, Minus } from "lucide-react";
import { cn } from "../../lib/cn";

export function Checkbox({ className, ...props }: ComponentProps<typeof CheckboxPrimitive.Root>) {
  return (
    <CheckboxPrimitive.Root
      data-slot="checkbox"
      className={cn(
        "peer grid size-4 shrink-0 cursor-pointer place-items-center rounded-[4px] border border-input bg-card p-0 outline-none focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50 data-[state=checked]:border-primary data-[state=checked]:bg-primary data-[state=checked]:text-primary-foreground data-[state=indeterminate]:border-primary data-[state=indeterminate]:bg-primary data-[state=indeterminate]:text-primary-foreground",
        className,
      )}
      {...props}
    >
      <CheckboxPrimitive.Indicator data-slot="checkbox-indicator" className="grid place-items-center leading-none text-current">
        {props.checked === "indeterminate" ? <Minus className="size-3.5" strokeWidth={3} /> : <Check className="size-3.5" strokeWidth={3} />}
      </CheckboxPrimitive.Indicator>
    </CheckboxPrimitive.Root>
  );
}

/**
 * Drop-in for `<input type="checkbox">` built on the shadcn Checkbox: same `checked`, `disabled`, `id`,
 * `name` and `onChange(e)` with `e.target.checked`, plus `indeterminate` instead of setting it via a ref.
 */
export function CheckboxInput({
  checked,
  indeterminate,
  onChange,
  name,
  ...props
}: Omit<ComponentProps<typeof CheckboxPrimitive.Root>, "checked" | "onChange" | "onCheckedChange"> & {
  checked: boolean;
  indeterminate?: boolean;
  onChange?: (e: ChangeEvent<HTMLInputElement>) => void;
}) {
  return (
    <Checkbox
      {...props}
      name={name}
      checked={indeterminate && !checked ? "indeterminate" : checked}
      onCheckedChange={(state) => {
        const target = { checked: state === true, name: name ?? "", value: "on" };
        onChange?.({ target, currentTarget: target } as unknown as ChangeEvent<HTMLInputElement>);
      }}
    />
  );
}
