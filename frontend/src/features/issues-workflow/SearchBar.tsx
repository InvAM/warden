import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { errorMessage, isAdmin, type IssueSort } from "../../api";
import { useOrg } from "../../session";
import { useConfirm, useToast } from "../../components/feedback";
import { Icon } from "../../components/Icon";
import { Field, Spinner } from "../../components/ui";
import { useAsync } from "../../lib/hooks";
import { wfApi, type SavedSearch, type SearchTag, type SearchVisibility } from "./api";
import { useMembers } from "./Assignee";
import { WfIcon } from "./icons";
import {
  DATE_KEYS,
  DATE_VALUES,
  IS_VALUES,
  LEVEL_VALUES,
  SEARCH_KEYS,
  hasToken,
  quoteValue,
  replaceToken,
  toggleToken,
  tokenAt,
} from "./search";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { cn } from "../../lib/cn";
import { CheckboxInput } from "../../components/ui/checkbox";

interface Props {
  org: string;
  project: string;
  /** Applied query (from the URL). */
  query: string;
  sort: IssueSort;
  onSearch: (query: string) => void;
  /** Apply a saved / pinned search (query + sort). */
  onApply: (query: string, sort: IssueSort, replace?: boolean) => void;
  /** True when the list opened without a `query` param: the pinned search (if any) is applied once. */
  autoApplyPinned: boolean;
  /** Controls placed on the search row, between the box and the saved-searches menu (filters, sort). */
  trailing?: ReactNode;
}

interface Suggestion {
  id: string;
  label: ReactNode;
  hint?: string;
  section: string;
  apply: () => void;
}

const QUICK: { token: string; label: string; conflicts: RegExp | null }[] = [
  { token: "assigned:me", label: "Asignados a mí", conflicts: /^!?(assigned:|is:(un)?assigned$)/ },
  { token: "is:unassigned", label: "Sin asignar", conflicts: /^!?(assigned:|is:(un)?assigned$)/ },
  { token: "is:bookmarked", label: "Favoritos", conflicts: null },
  { token: "is:subscribed", label: "Siguiendo", conflicts: null },
];

/** Quick views (assigned to me, unassigned, favorites, following): toggles of search tokens. */
export function IssueQuickViews({ query, onSearch }: { query: string; onSearch: (query: string) => void }) {
  return (
    <div className="wf-quick" role="group" aria-label="Vistas rápidas">
      {QUICK.map((q) => {
        const on = hasToken(query, q.token);
        return (
          <button
            key={q.token}
            type="button"
            className={`wf-chip${on ? " is-on" : ""}`}
            aria-pressed={on}
            onClick={() => onSearch(toggleToken(query, q.token, q.conflicts).trim())}
          >
            {q.label}
          </button>
        );
      })}
    </div>
  );
}

export function IssueSearchBar({ org, project, query, sort, onSearch, onApply, autoApplyPinned, trailing }: Props) {
  const { role } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const [text, setText] = useState(query);
  const [caret, setCaret] = useState(query.length);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [help, setHelp] = useState(false);
  const [saving, setSaving] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const listId = useId();

  useEffect(() => setText(query), [query]);

  const members = useMembers(org);
  const tags = useAsync(() => wfApi.searchTags(org, project).catch(() => [] as SearchTag[]), [org, project]);
  const recent = useAsync(() => wfApi.recent(org, project).catch(() => []), [org, project]);
  const saved = useAsync(() => wfApi.savedSearches(org, project), [org, project]);
  const pinned = useAsync(() => wfApi.pinned(org, project).then((r) => r.pinned), [org, project]);

  // Apply the pinned search once when the list opens without an explicit query.
  const pinnedApplied = useRef(false);
  useEffect(() => {
    if (pinnedApplied.current || pinned.data === undefined) return;
    pinnedApplied.current = true;
    if (autoApplyPinned && pinned.data && (pinned.data.query || pinned.data.sort !== "lastSeen")) {
      onApply(pinned.data.query, pinned.data.sort, true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pinned.data]);

  useEffect(() => {
    if (!open && !help) return;
    const onDown = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) {
        setOpen(false);
        setHelp(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open, help]);

  const submit = (value = text) => {
    const q = value.trim();
    setOpen(false);
    setActive(-1);
    onSearch(q);
    if (q) {
      wfApi.addRecent(org, project, q).then(recent.reload, () => undefined);
    }
  };

  const setInput = (value: string, pos: number, keepOpen = true) => {
    setText(value);
    setCaret(pos);
    setOpen(keepOpen);
    setActive(-1);
    requestAnimationFrame(() => {
      input.current?.focus();
      input.current?.setSelectionRange(pos, pos);
    });
  };

  const suggestions = useMemo<Suggestion[]>(() => {
    const token = tokenAt(text, caret);
    const tagList = tags.data ?? [];
    const out: Suggestion[] = [];
    const neg = token.negated ? "!" : "";
    const putValue = (key: string, value: string) => {
      const next = replaceToken(text, token, `${neg}${key}:${value}`, true);
      setInput(next.text, next.caret);
    };
    if (token.key !== null) {
      const key = token.key;
      const lower = key.toLowerCase();
      const prefix = token.value.replace(/^[<>]=?|^=/, "").toLowerCase();
      const values: { value: string; hint?: string }[] = [];
      if (lower === "is") values.push(...IS_VALUES);
      else if (lower === "assigned") {
        values.push({ value: "me", hint: "Asignados a mí" }, { value: "none", hint: "Sin asignar" });
        for (const m of members ?? []) values.push({ value: m.email, hint: m.name || undefined });
      } else if (lower === "level") values.push(...LEVEL_VALUES.map((value) => ({ value })));
      else if (DATE_KEYS.has(lower)) values.push(...DATE_VALUES);
      else if (lower === "timesseen") values.push({ value: ">10" }, { value: ">100" }, { value: ">1000" });
      else {
        const tag = tagList.find((t) => t.key === key);
        for (const v of tag?.values ?? []) values.push({ value: quoteValue(v) });
      }
      for (const v of values) {
        if (prefix && !v.value.toLowerCase().includes(prefix)) continue;
        out.push({
          id: `v:${v.value}`,
          section: `Valores de ${key}`,
          label: (
            <code>
              {neg}
              {key}:{v.value}
            </code>
          ),
          hint: v.hint,
          apply: () => putValue(key, v.value),
        });
        if (out.length >= 12) break;
      }
      return out;
    }

    const prefix = token.value.toLowerCase();
    if (!text.trim()) {
      for (const r of (recent.data ?? []).slice(0, 5)) {
        out.push({
          id: `r:${r.query}`,
          section: "Búsquedas recientes",
          label: <code>{r.query}</code>,
          apply: () => {
            setText(r.query);
            submit(r.query);
          },
        });
      }
    }
    const putKey = (key: string) => {
      const next = replaceToken(text, token, `${neg}${key}:`, false);
      setInput(next.text, next.caret);
    };
    for (const k of SEARCH_KEYS) {
      if (prefix && !k.key.toLowerCase().startsWith(prefix)) continue;
      out.push({ id: `k:${k.key}`, section: "Filtros", label: <code>{k.key}:</code>, hint: k.hint, apply: () => putKey(k.key) });
    }
    const builtin = new Set(["environment", "release", "level"]);
    for (const t of tagList) {
      if (builtin.has(t.key) || (prefix && !t.key.toLowerCase().startsWith(prefix))) continue;
      out.push({
        id: `t:${t.key}`,
        section: "Etiquetas",
        label: <code>{t.key}:</code>,
        hint: t.values.slice(0, 3).join(", "),
        apply: () => putKey(t.key),
      });
      if (out.length >= 24) break;
    }
    return prefix && out.length === 0 ? [] : out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, caret, tags.data, recent.data, members]);

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setActive((a) => Math.min(a + 1, suggestions.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, -1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (open && active >= 0 && suggestions[active]) suggestions[active].apply();
      else submit();
    } else if (e.key === "Tab" && open && active >= 0 && suggestions[active]) {
      e.preventDefault();
      suggestions[active].apply();
    } else if (e.key === "Escape") {
      // I: the first Esc closes the suggestions; the next one leaves the field (the text is kept, not cleared).
      e.preventDefault();
      if (showList) setOpen(false);
      else {
        setOpen(false);
        e.currentTarget.blur();
      }
    }
  };

  const syncCaret = () => setCaret(input.current?.selectionStart ?? text.length);
  const showList = open && suggestions.length > 0;
  let lastSection = "";

  const pinnedNow = pinned.data;
  const isPinned = !!pinnedNow && pinnedNow.query === query && pinnedNow.sort === sort;

  const togglePin = async () => {
    try {
      if (isPinned) {
        await wfApi.unpin(org, project);
        toast.success("Búsqueda predeterminada quitada");
      } else {
        await wfApi.pin(org, project, { query, sort });
        toast.success("Esta búsqueda se abrirá por defecto en este proyecto");
      }
      pinned.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const removeSaved = async (s: SavedSearch) => {
    const ok = await confirm({
      title: `¿Eliminar «${s.name}»?`,
      body: s.visibility === "organization" ? "Es una búsqueda de toda la organización: desaparecerá para todos." : undefined,
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!ok) return;
    try {
      await wfApi.deleteSavedSearch(org, project, s.id);
      saved.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="wf-search" ref={wrap}>
      <div className="wf-search-row">
        <div className="search-box wf-search-box">
          <Icon name="search" size={16} />
          <label htmlFor="issue-search" className="sr-only">
            Buscar issues
          </label>
          <Input
            ref={input}
            id="issue-search"
            type="search"
            aria-keyshortcuts="/"
            role="combobox"
            aria-expanded={showList}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={showList && active >= 0 ? `${listId}-${active}` : undefined}
            autoComplete="off"
            spellCheck={false}
            className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0 wf-search-input"
            placeholder="is:unresolved assigned:me browser:Chrome… o texto libre (Enter para buscar)"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCaret(e.target.selectionStart ?? e.target.value.length);
              setOpen(true);
              setActive(-1);
            }}
            onFocus={() => setOpen(true)}
            onClick={syncCaret}
            onKeyUp={(e) => {
              if (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "Home" || e.key === "End") syncCaret();
            }}
            onKeyDown={onKey}
          />
          {text && (
            <Button
              type="button"
              variant="ghost" size="icon-xs"
              aria-label="Limpiar búsqueda"
              onClick={() => {
                setText("");
                if (query) onSearch("");
                input.current?.focus();
              }}
            >
              <Icon name="x" size={14} />
            </Button>
          )}
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            className={cn(help && "is-on bg-muted text-foreground")}
            aria-label="Ayuda de búsqueda"
            aria-expanded={help}
            onClick={() => {
              setHelp((h) => !h);
              setOpen(false);
            }}
          >
            <WfIcon name="help" size={16} />
          </Button>
        </div>
        {trailing}
        <SavedMenu
          saved={saved.data ?? []}
          loading={saved.loading && !saved.data}
          query={query}
          sort={sort}
          isPinned={isPinned}
          pinnedQuery={pinnedNow?.query ?? null}
          onApply={(s) => onApply(s.query, s.sort)}
          onDelete={removeSaved}
          onSave={() => setSaving(true)}
          onTogglePin={() => void togglePin()}
          onClearRecent={async () => {
            await wfApi.clearRecent(org, project).catch(() => undefined);
            recent.reload();
            toast.success("Búsquedas recientes borradas");
          }}
        />
      </div>

      {showList && (
        <ul className="menu menu-start menu-below wf-suggest" role="listbox" id={listId} aria-label="Sugerencias de búsqueda">
          {suggestions.map((s, i) => {
            const head = s.section !== lastSection ? s.section : null;
            lastSection = s.section;
            return (
              <li key={s.id} role="none">
                {head && <div className="menu-header wf-suggest-head">{head}</div>}
                <div
                  role="option"
                  id={`${listId}-${i}`}
                  aria-selected={i === active}
                  className={`menu-item${i === active ? " is-active" : ""}`}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => s.apply()}
                >
                  <span className="menu-label">{s.label}</span>
                  {s.hint && <span className="menu-hint">{s.hint}</span>}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {help && (
        <SyntaxHelp
          onPick={(example) => {
            const base = text.trim();
            const next = base ? `${base} ${example}` : example;
            setHelp(false);
            setInput(next, next.length, false);
          }}
        />
      )}

      {pinnedNow && (pinnedNow.query || pinnedNow.sort !== "lastSeen") && !isPinned && (
        <div className="wf-quick">
          <button type="button" className="wf-chip wf-chip-pinned" onClick={() => onApply(pinnedNow.query, pinnedNow.sort)}>
            <WfIcon name="pin" size={12} /> Volver a la búsqueda predeterminada
          </button>
        </div>
      )}

      {saving && (
        <SaveSearchDialog
          admin={isAdmin(role)}
          query={query}
          onCancel={() => setSaving(false)}
          onSave={async (input) => {
            try {
              await wfApi.createSavedSearch(org, project, { ...input, query, sort });
              toast.success(`Búsqueda «${input.name}» guardada`);
              setSaving(false);
              saved.reload();
            } catch (err) {
              toast.error(errorMessage(err));
            }
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------- saved searches menu

function SavedMenu({
  saved,
  loading,
  query,
  sort,
  isPinned,
  pinnedQuery,
  onApply,
  onDelete,
  onSave,
  onTogglePin,
  onClearRecent,
}: {
  saved: SavedSearch[];
  loading: boolean;
  query: string;
  sort: IssueSort;
  isPinned: boolean;
  pinnedQuery: string | null;
  onApply: (s: SavedSearch) => void;
  onDelete: (s: SavedSearch) => void;
  onSave: () => void;
  onTogglePin: () => void;
  onClearRecent: () => void;
}) {
  const current = saved.find((s) => s.query === query && s.sort === sort);

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="outline" className={cn("wf-saved-btn", current && "is-active")}>
          <WfIcon name="bookmark" size={15} filled={!!current} />
          <span className="wf-saved-label">{current ? current.name : "Búsquedas"}</span>
          <Icon name="chevronDown" size={14} />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-[min(22rem,calc(100vw-2rem))]" aria-label="Búsquedas guardadas">
        <DropdownMenuLabel>Búsquedas guardadas</DropdownMenuLabel>
        {loading && (
          <p className="flex items-center gap-2 px-2 py-1.5 text-sm text-muted-foreground">
            <Spinner size={12} /> Cargando…
          </p>
        )}
        {!loading && saved.length === 0 && <p className="px-2 py-1.5 text-sm text-muted-foreground">Aún no hay búsquedas guardadas.</p>}
        {saved.map((s) => (
          <div key={s.id} className="flex items-center gap-1" role="none">
            <DropdownMenuItem className="min-w-0 flex-1 flex-col items-start gap-0.5" onSelect={() => onApply(s)}>
              <span className="flex flex-wrap items-center gap-1.5">
                {s.name}
                {s.visibility === "organization" && <span className="tag-pill wf-pill">Organización</span>}
                {s.allProjects && <span className="tag-pill wf-pill">Todos los proyectos</span>}
              </span>
              <code className="w-full truncate text-xs text-muted-foreground">{s.query || "(sin filtros)"}</code>
            </DropdownMenuItem>
            {s.canEdit && (
              <DropdownMenuItem variant="destructive" aria-label={`Eliminar búsqueda ${s.name}`} title="Eliminar" onSelect={() => onDelete(s)}>
                <Icon name="trash" size={14} />
              </DropdownMenuItem>
            )}
          </div>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={onSave}>
          <Icon name="plus" size={16} /> Guardar búsqueda actual…
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={onTogglePin} className="flex-wrap">
          <WfIcon name="pin" size={16} />
          <span>{isPinned ? "Quitar como predeterminada" : "Usar como predeterminada"}</span>
          {!isPinned && pinnedQuery !== null && (
            <span className="w-full truncate pl-6 text-xs text-muted-foreground" title={pinnedQuery}>
              reemplaza «{pinnedQuery || "sin filtros"}»
            </span>
          )}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={onClearRecent}>
          <WfIcon name="history" size={16} /> Borrar búsquedas recientes
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function SaveSearchDialog({
  admin,
  query,
  onCancel,
  onSave,
}: {
  admin: boolean;
  query: string;
  onCancel: () => void;
  onSave: (input: { name: string; visibility: SearchVisibility; allProjects: boolean }) => Promise<void>;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState("");
  const [visibility, setVisibility] = useState<SearchVisibility>("owner");
  const [allProjects, setAllProjects] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className="dialog"
      aria-labelledby="wf-save-title"
      onCancel={(e) => {
        e.preventDefault();
        onCancel();
      }}
    >
      <form
        className="dialog-body"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!name.trim()) return;
          setBusy(true);
          await onSave({ name: name.trim(), visibility, allProjects });
          setBusy(false);
        }}
      >
        <h2 id="wf-save-title">Guardar búsqueda</h2>
        <div className="dialog-text">
          <code className="wf-code">{query || "(sin filtros)"}</code>
        </div>
        <Field label="Nombre" htmlFor="wf-save-name">
          <Input
            id="wf-save-name"
            
            maxLength={100}
            required
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Ej. Errores de checkout"
          />
        </Field>
        {admin && (
          <Field label="Visible para" htmlFor="wf-save-vis">
            <NativeSelect id="wf-save-vis" value={visibility} onChange={(e) => setVisibility(e.target.value as SearchVisibility)}>
              <option value="owner">Solo yo</option>
              <option value="organization">Toda la organización</option>
            </NativeSelect>
          </Field>
        )}
        <label className="wf-checkline">
          <CheckboxInput checked={allProjects} onChange={(e) => setAllProjects(e.target.checked)} /> Disponible en todos los
          proyectos
        </label>
        <div className="dialog-actions">
          <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>
            Cancelar
          </Button>
          <Button type="submit" disabled={busy || !name.trim()}>
            {busy && <Spinner size={14} />} Guardar
          </Button>
        </div>
      </form>
    </dialog>
  );
}

// ---------------------------------------------------------------- syntax help

const HELP: [string, string][] = [
  ["is:unresolved", "Estado: unresolved, resolved, ignored"],
  ["is:assigned", "También unassigned, bookmarked (favoritos) y subscribed (siguiendo)"],
  ["assigned:me", "Asignado a mí, a nadie (none) o a un email"],
  ["level:>=warning", "Nivel o rango de niveles"],
  ["environment:production", "Algún evento en ese entorno"],
  ["release:2.4.*", "Release con comodín *"],
  ["browser:Chrome", "Cualquier etiqueta clave:valor (tenant:acme, os:Windows…)"],
  ["user.email:ana@cliente.pe", "Usuario afectado (también user.id, user.username, user.ip)"],
  ["firstSeen:-24h", "Nuevos en las últimas 24 h (age: es lo mismo)"],
  ["lastSeen:+7d", "Sin eventos hace más de 7 días; también fechas: lastSeen:>2026-01-31"],
  ["timesSeen:>100", "Más de 100 eventos"],
  ["!environment:staging", "Negación con !"],
  ['message:"connection reset"', "Valores con espacios entre comillas"],
];

function SyntaxHelp({ onPick }: { onPick: (example: string) => void }) {
  return (
    <div className="menu menu-end menu-below wf-help" role="dialog" aria-label="Sintaxis de búsqueda">
      <div className="menu-header">Sintaxis de búsqueda</div>
      <p className="muted small wf-help-intro">
        Combina filtros separados por espacios (se cumplen todos). El texto libre busca en el título y el culpable; un ID como{" "}
        <code className="wf-code">BACKEND-1A</code> abre ese issue.
      </p>
      <ul className="wf-help-list">
        {HELP.map(([example, hint]) => (
          <li key={example}>
            <button type="button" className="menu-item" onClick={() => onPick(example)}>
              <code className="wf-help-code">{example}</code>
              <span className="menu-hint">{hint}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
