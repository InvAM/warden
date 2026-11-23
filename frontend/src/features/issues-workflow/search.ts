// Client-side helpers for the issue search syntax (the server is the source of truth: issues/search.py).

export interface KeyInfo {
  key: string;
  hint: string;
  example: string;
}

export const SEARCH_KEYS: KeyInfo[] = [
  { key: "is", hint: "Estado, asignación, favoritos o suscripción", example: "is:unresolved" },
  { key: "assigned", hint: "Asignado a: me, none o un email", example: "assigned:me" },
  { key: "level", hint: "Nivel; admite >=, >, <, <=", example: "level:>=warning" },
  { key: "environment", hint: "Entorno de algún evento", example: "environment:production" },
  { key: "release", hint: "Release de algún evento (admite *)", example: "release:2.4.*" },
  { key: "firstSeen", hint: "Visto por primera vez (-24h, +7d o una fecha)", example: "firstSeen:-24h" },
  { key: "age", hint: "Igual que firstSeen", example: "age:-7d" },
  { key: "lastSeen", hint: "Visto por última vez", example: "lastSeen:-1h" },
  { key: "timesSeen", hint: "Cantidad de eventos; admite >, >=, <, <=", example: "timesSeen:>10" },
  { key: "user.email", hint: "Email del usuario afectado", example: "user.email:ana@cliente.pe" },
  { key: "user.id", hint: "ID del usuario afectado", example: "user.id:42" },
  { key: "user.username", hint: "Usuario afectado", example: "user.username:ana" },
  { key: "user.ip", hint: "IP del usuario afectado", example: "user.ip:190.42.17.8" },
  { key: "message", hint: "Texto en el título o culpable (admite *)", example: 'message:"connection reset"' },
];

export const IS_VALUES: { value: string; hint: string }[] = [
  { value: "unresolved", hint: "Pendientes" },
  { value: "resolved", hint: "Corregidos" },
  { value: "ignored", hint: "Ignorados" },
  { value: "assigned", hint: "Con alguien asignado" },
  { value: "unassigned", hint: "Sin asignar" },
  { value: "bookmarked", hint: "Mis favoritos" },
  { value: "subscribed", hint: "Issues que sigo" },
];

export const LEVEL_VALUES = ["fatal", "error", "warning", "info", "debug", ">=warning", ">=error"];
export const DATE_VALUES = [
  { value: "-1h", hint: "en la última hora" },
  { value: "-24h", hint: "en las últimas 24 horas" },
  { value: "-7d", hint: "en los últimos 7 días" },
  { value: "-30d", hint: "en los últimos 30 días" },
  { value: "+7d", hint: "hace más de 7 días" },
];
export const DATE_KEYS = new Set(["firstseen", "lastseen", "age"]);

export interface TokenAtCaret {
  start: number;
  end: number;
  text: string;
  negated: boolean;
  key: string | null;
  value: string;
}

/** The whitespace-delimited token under the caret (quotes are not tracked; good enough for suggestions). */
export function tokenAt(input: string, caret: number): TokenAtCaret {
  let start = caret;
  while (start > 0 && !/\s/.test(input[start - 1])) start--;
  let end = caret;
  while (end < input.length && !/\s/.test(input[end])) end++;
  const text = input.slice(start, end);
  const negated = text.startsWith("!");
  const body = negated ? text.slice(1) : text;
  const colon = body.indexOf(":");
  if (colon === -1) return { start, end, text, negated, key: null, value: body };
  return { start, end, text, negated, key: body.slice(0, colon), value: body.slice(colon + 1).replace(/^"/, "") };
}

export function quoteValue(value: string): string {
  return /[\s"]/.test(value) ? `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"` : value;
}

/** Replace the token under the caret; returns the new text and caret position. */
export function replaceToken(input: string, token: TokenAtCaret, replacement: string, trailingSpace: boolean) {
  const before = input.slice(0, token.start);
  const after = input.slice(token.end).replace(/^\s+/, "");
  const separator = trailingSpace || after ? " " : "";
  return {
    text: before + replacement + separator + after,
    caret: before.length + replacement.length + (trailingSpace ? 1 : 0),
  };
}

/** Add or remove a whole token (quick filter chips). */
export function toggleToken(query: string, token: string, conflicts: RegExp | null = null): string {
  const parts = query.split(/\s+/).filter(Boolean);
  if (parts.includes(token)) return parts.filter((p) => p !== token).join(" ");
  const kept = conflicts ? parts.filter((p) => !conflicts.test(p)) : parts;
  return [...kept, token].join(" ");
}

export function hasToken(query: string, token: string): boolean {
  return query.split(/\s+/).includes(token);
}
