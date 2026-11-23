import { PatternTag } from "../access/people";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import type { Member } from "../../api";
import { useMe } from "../../session";
import { Avatar, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { displayName, loadMembers, type WorkflowUser } from "./api";
import { WfIcon } from "./icons";
import { Input } from "../../components/ui/input";

export function useMembers(org: string): Member[] | null {
  const [members, setMembers] = useState<Member[] | null>(null);
  useEffect(() => {
    let alive = true;
    loadMembers(org).then(
      (m) => alive && setMembers(m),
      () => alive && setMembers([]),
    );
    return () => {
      alive = false;
    };
  }, [org]);
  return members;
}

export function UserAvatar({ user, size = 22 }: { user: WorkflowUser; size?: number }) {
  return <Avatar name={user.name} email={user.email} picture={user.picture} size={size} />;
}

/** Popover with a member search box. `onPick(null)` = unassign. */
export function AssigneePicker({
  org,
  current,
  onPick,
  trigger,
  align = "end",
  label = "Asignar a",
}: {
  org: string;
  current: WorkflowUser | null | undefined;
  onPick: (user: WorkflowUser | null) => Promise<void> | void;
  trigger: (p: { onClick: () => void; "aria-expanded": boolean; "aria-haspopup": "dialog"; "aria-controls": string }) => ReactNode;
  align?: "start" | "end";
  label?: string;
}) {
  const { user: me } = useMe();
  const members = useMembers(org);
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(0);
  const id = useId();
  const wrap = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setFilter("");
    setActive(0);
    requestAnimationFrame(() => input.current?.focus());
    const onDown = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const patternIds = useMemo(() => new Set((members ?? []).filter((m) => m.platformRole).map((m) => m.userId)), [members]);
  const options = useMemo(() => {
    const q = filter.trim().toLowerCase();
    const list = (members ?? [])
      .map((m): WorkflowUser => ({ id: m.userId, email: m.email, name: m.name, picture: m.picture }))
      .filter((u) => !q || u.email.toLowerCase().includes(q) || (u.name || "").toLowerCase().includes(q));
    // Me first, then members by name, then Pattern people (platform admins).
    const rank = (u: WorkflowUser) => (u.id === me.id ? 0 : patternIds.has(u.id) ? 2 : 1);
    list.sort((a, b) => rank(a) - rank(b) || displayName(a).localeCompare(displayName(b), "es"));
    return list;
  }, [members, filter, me.id, patternIds]);

  const rows: { key: string; user: WorkflowUser | null }[] = [
    ...options.map((u) => ({ key: `u${u.id}`, user: u })),
    ...(current ? [{ key: "none", user: null }] : []),
  ];

  const pick = async (user: WorkflowUser | null) => {
    setBusy(true);
    try {
      await onPick(user);
      setOpen(false);
    } finally {
      setBusy(false);
    }
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, rows.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter" && rows[active]) {
      e.preventDefault();
      void pick(rows[active].user);
    }
  };

  return (
    <div className="menu-wrap wf-picker" ref={wrap}>
      {trigger({ onClick: () => setOpen((o) => !o), "aria-expanded": open, "aria-haspopup": "dialog", "aria-controls": id })}
      {open && (
        <div className={`menu menu-${align} menu-below wf-popover`} id={id} role="dialog" aria-label={label} onKeyDown={onKey}>
          <div className="wf-popover-search">
            <Icon name="search" size={14} />
            <Input
              ref={input}
              className="h-8 border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
              placeholder="Buscar miembro…"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                setActive(0);
              }}
              aria-label="Buscar miembro"
            />
            {busy && <Spinner size={14} />}
          </div>
          <div className="wf-popover-list" role="listbox" aria-label={label}>
            {members === null && <p className="muted small wf-popover-empty">Cargando miembros…</p>}
            {members !== null && options.length === 0 && <p className="muted small wf-popover-empty">Ningún miembro coincide.</p>}
            {rows.map((row, i) => (
              <button
                key={row.key}
                type="button"
                role="option"
                aria-selected={row.user ? current?.id === row.user.id : false}
                className={`menu-item${i === active ? " is-active" : ""}`}
                disabled={busy}
                onMouseEnter={() => setActive(i)}
                onClick={() => void pick(row.user)}
              >
                {row.user ? (
                  <>
                    <span className="menu-icon">
                      <UserAvatar user={row.user} size={20} />
                    </span>
                    <span className="menu-label wf-user-label">
                      <span>
                        {displayName(row.user)}
                        {row.user.id === me.id && <span className="muted"> (tú)</span>}
                        {patternIds.has(row.user.id) && <PatternTag role="admin" />}
                      </span>
                      <span className="muted small truncate">{row.user.email}</span>
                    </span>
                    {current?.id === row.user.id && <span className="menu-check" aria-hidden="true">✓</span>}
                  </>
                ) : (
                  <>
                    <span className="menu-icon">
                      <Icon name="x" size={16} />
                    </span>
                    <span className="menu-label">Quitar asignación</span>
                  </>
                )}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/** Compact assignee chip for list rows. */
export function AssigneeChip({ user }: { user: WorkflowUser | null | undefined }) {
  if (!user) {
    return (
      <span className="wf-assignee-empty" title="Sin asignar">
        <WfIcon name="userPlus" size={15} />
        <span className="sr-only">Sin asignar</span>
      </span>
    );
  }
  return (
    <span className="wf-assignee" title={`Asignado a ${displayName(user)} (${user.email})`}>
      <UserAvatar user={user} size={24} />
      <span className="sr-only">Asignado a {displayName(user)}</span>
    </span>
  );
}
