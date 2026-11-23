import { Fragment, useState, type ReactNode } from "react";
import { Icon } from "../../components/Icon";

export interface AiColumn<T> {
  label: ReactNode;
  cell: (row: T) => ReactNode;
  /** Extra class for the cell (e.g. "perf-bad" when the value is a failure count above zero). */
  tone?: (row: T) => string | undefined;
}

/**
 * The AI page tables: a name column, a few headline columns with the same width and centered text, and a
 * chevron that opens the row's technical details underneath. Clicking anywhere on the row (except a link)
 * also toggles it.
 */
export function AiTable<T>({
  label,
  rows,
  rowKey,
  name,
  columns,
  details,
}: {
  label: string;
  rows: T[];
  rowKey: (row: T) => string;
  name: { label: ReactNode; cell: (row: T) => ReactNode };
  columns: AiColumn<T>[];
  details: (row: T) => ReactNode;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (key: string) =>
    setOpen((s) => {
      const next = new Set(s);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const span = columns.length + 2;
  return (
    <div className="table-scroll">
      <table className="data-table ai-table" aria-label={label}>
        <colgroup>
          <col className="ai-col-name" />
          {columns.map((_, i) => (
            <col key={i} />
          ))}
          <col className="ai-col-toggle" />
        </colgroup>
        <thead>
          <tr>
            <th scope="col">{name.label}</th>
            {columns.map((c, i) => (
              <th key={i} scope="col">
                {c.label}
              </th>
            ))}
            <th scope="col">
              <span className="sr-only">Detalles</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const key = rowKey(row);
            const isOpen = open.has(key);
            return (
              <Fragment key={key}>
                <tr
                  className={`ai-row${isOpen ? " is-open" : ""}`}
                  onClick={(e) => {
                    if ((e.target as HTMLElement).closest("a, button")) return;
                    toggle(key);
                  }}
                >
                  <td>{name.cell(row)}</td>
                  {columns.map((c, i) => (
                    <td key={i} className={c.tone?.(row)}>
                      {c.cell(row)}
                    </td>
                  ))}
                  <td>
                    <button
                      type="button"
                      className="ai-toggle"
                      aria-expanded={isOpen}
                      aria-label={isOpen ? "Ocultar detalles técnicos" : "Ver detalles técnicos"}
                      onClick={() => toggle(key)}
                    >
                      <Icon name="chevronDown" size={16} />
                    </button>
                  </td>
                </tr>
                {isOpen && (
                  <tr className="ai-detail">
                    <td colSpan={span}>{details(row)}</td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Label / value pairs for a row's technical details. */
export function TechList({ items, children }: { items: [ReactNode, ReactNode][]; children?: ReactNode }) {
  return (
    <div className="ai-tech">
      <dl>
        {items.map(([k, v], i) => (
          <div key={i}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      {children}
    </div>
  );
}
