const compact = new Intl.NumberFormat("es-PE", { notation: "compact", maximumFractionDigits: 1 });
const full = new Intl.NumberFormat("es-PE");

export function formatCount(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return n >= 10_000 ? compact.format(n) : full.format(n);
}

export function slugify(name: string): string {
  return name
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 50);
}

export function initials(name: string | null | undefined, email?: string): string {
  const src = (name || email || "?").trim();
  const parts = src.split(/[\s._@-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return src.slice(0, 2).toUpperCase();
}

export function stringify(value: unknown): string {
  if (value === null) return "null";
  if (value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Normalizes dicts, lists of pairs and query strings into [key, value] rows. */
export function toPairs(value: unknown): [string, string][] {
  if (value === null || value === undefined) return [];
  if (typeof value === "string") {
    const s = value.startsWith("?") ? value.slice(1) : value;
    if (!s) return [];
    if (s.includes("=")) return [...new URLSearchParams(s).entries()];
    return [["", s]];
  }
  if (Array.isArray(value)) {
    return value.map((item, i): [string, string] =>
      Array.isArray(item) && item.length >= 2
        ? [String(item[0]), stringify(item[1])]
        : [String(i), stringify(item)],
    );
  }
  if (isPlainObject(value)) {
    return Object.entries(value).map(([k, v]): [string, string] => [k, stringify(v)]);
  }
  return [["", stringify(value)]];
}

/** Picks a string field from an untyped object. */
export function str(obj: Record<string, unknown> | null | undefined, key: string): string | undefined {
  const v = obj?.[key];
  if (v === null || v === undefined || v === "") return undefined;
  return typeof v === "string" ? v : String(v);
}
