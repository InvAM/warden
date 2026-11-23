import { Menu, type MenuItem } from "./Menu";
import { Icon } from "./Icon";
import { Button } from "./ui/button";

/** The "…" button that holds a page's secondary and destructive actions, so the header keeps one main action. */
export function MoreActions({ items, label = "Más acciones" }: { items: MenuItem[]; label?: string }) {
  return (
    <Menu
      label={label}
      align="end"
      items={items}
      trigger={(p) => (
        <Button type="button" variant="outline" size="icon" aria-label={label} title={label} {...p}>
          <Icon name="more" size={18} />
        </Button>
      )}
    />
  );
}
