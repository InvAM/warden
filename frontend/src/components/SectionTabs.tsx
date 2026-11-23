import { useEffect, useLayoutEffect, useRef, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs";
import { Icon, type IconName } from "./Icon";
import { NativeSelect } from "./ui/native-select";
import { cn } from "../lib/cn";
import { useEdgeFade } from "../lib/hooks";

export interface SectionTab {
  id: string;
  label: string;
  icon?: IconName;
  /** Extra hash ids that open this tab (anchors of blocks inside it, e.g. "peligro" inside "general"). */
  aliases?: string[];
  /** Small number next to the label (how many rows the tab holds). */
  count?: number;
  content: ReactNode;
}

/**
 * Long settings pages split into tabs. The open tab lives in the URL hash, so old deep links
 * (`settings#claves`) keep working and the browser back button moves between tabs.
 * `nested`: the page already has a row of tabs above (organization settings); on phones this second
 * level becomes a select instead of another scrolling tab strip.
 */
export function SectionTabs({
  tabs,
  label,
  nested = false,
  size = "default",
  className,
}: {
  tabs: SectionTab[];
  label: string;
  nested?: boolean;
  /** "lg": taller tabs with more room between them, for a page whose main content lives in the tabs. */
  size?: "default" | "lg";
  className?: string;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const hash = decodeURIComponent(location.hash.slice(1));
  const owner = tabs.find((t) => t.id === hash || t.aliases?.includes(hash));
  const value = owner?.id ?? tabs[0]?.id;

  // An alias points at a block inside the tab: bring it into view once the tab has rendered.
  useEffect(() => {
    if (!owner || hash === owner.id) return;
    requestAnimationFrame(() => document.getElementById(hash)?.scrollIntoView({ block: "start" }));
  }, [hash, owner]);

  // Switching tabs must not move the tab strip: remember where it was and scroll back to it after render
  // (a shorter tab would otherwise let the page shrink and jump).
  const listRef = useRef<HTMLDivElement>(null);
  const anchor = useRef<number | null>(null);
  useEdgeFade(listRef);
  useLayoutEffect(() => {
    if (anchor.current === null || !listRef.current) return;
    window.scrollBy(0, listRef.current.getBoundingClientRect().top - anchor.current);
    anchor.current = null;
  }, [value]);

  const go = (v: string) => {
    anchor.current = listRef.current?.getBoundingClientRect().top ?? null;
    navigate({ pathname: location.pathname, search: location.search, hash: v === tabs[0]?.id ? "" : v }, { replace: true });
  };

  return (
    <Tabs value={value} onValueChange={go} className={className}>
      {nested && (
        <NativeSelect aria-label={label} value={value} onChange={(e) => go(e.target.value)} className="sm:hidden">
          {tabs.map((t) => (
            <option key={t.id} value={t.id}>
              {t.label}
            </option>
          ))}
        </NativeSelect>
      )}
      <TabsList ref={listRef} aria-label={label} className={cn(nested && "max-sm:hidden", size === "lg" && "gap-3")}>
        {tabs.map((t) => (
          <TabsTrigger key={t.id} value={t.id} className={size === "lg" ? "h-11 px-4 text-[14.5px]" : undefined}>
            {t.icon && <Icon name={t.icon} />}
            {t.label}
            {t.count !== undefined && <span className="tab-count">{t.count}</span>}
          </TabsTrigger>
        ))}
      </TabsList>
      {tabs.map((t) => (
        <TabsContent key={t.id} value={t.id} className={size === "lg" ? "min-h-[calc(100vh-160px)]" : undefined}>
          {t.content}
        </TabsContent>
      ))}
    </Tabs>
  );
}
