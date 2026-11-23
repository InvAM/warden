"""Issue search syntax (`query` param of the issue list), Sentry-like.

    is:unresolved|resolved|ignored|assigned|unassigned|bookmarked|subscribed
    assigned:me|none|<email>        level:error  level:>=warning
    environment:prod  release:1.2.*  user.email:ana@x.pe  user.id:42  user.username:ana  user.ip:1.2.3.4
    firstSeen:-24h  age:-7d  lastSeen:-1h  lastSeen:+30d  firstSeen:>2026-01-31
    timesSeen:>10   message:"connection reset"   browser:Chrome  tenant:acme  (any other key = event tag)
    http.method:POST  (alias method:POST; the method of the request where the error happened)
    !key:value (negation)   key:"quoted value"   key:pre*fix (wildcard)   free text   PROJECT-1A (short id)

`parse_query` turns the string into `ParsedQuery` (raising `SearchError` with a Spanish message on bad syntax);
`issue_filter` turns it into a `Q` over `Issue`.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from django.db.models import BooleanField, CharField, Exists, F, Func, OuterRef, Q
from django.db.models.fields.json import KT
from django.db.models.functions import Cast, Upper
from django.utils import timezone

from .models import LEVELS, Event, IssueBookmark, IssueSubscription

MAX_QUERY_LENGTH = 1000
MAX_TERMS = 30

IS_VALUES = {"unresolved", "resolved", "ignored", "assigned", "unassigned", "bookmarked", "subscribed"}
STATUS_IS_VALUES = {"unresolved", "resolved", "ignored"}
# Severity, lowest first (for `level:>=warning`).
LEVEL_RANK = {name: rank for rank, name in enumerate(reversed(LEVELS))}
USER_FIELDS = {"user.id": "id", "user.email": "email", "user.username": "username", "user.ip": "ip_address"}
DATE_KEYS = {"firstseen": "first_seen", "age": "first_seen", "lastseen": "last_seen"}
# Canonical (lowercase) key -> display name used in messages and autocomplete.
KNOWN_KEYS = {
    "is": "is",
    "assigned": "assigned",
    "level": "level",
    "environment": "environment",
    "release": "release",
    "message": "message",
    "firstseen": "firstSeen",
    "age": "age",
    "lastseen": "lastSeen",
    "timesseen": "timesSeen",
    **{key: key for key in USER_FIELDS},
    "http.method": "http.method",
    "method": "http.method",
}
COMPARABLE = {"level", "firstseen", "lastseen", "age", "timesseen"}
OPERATORS = (">=", "<=", ">", "<", "=")

_KEY_RE = re.compile(r"(!?)([A-Za-z_][A-Za-z0-9_.\-]*):")
_RELATIVE_RE = re.compile(r"([+-]?)(\d{1,6})([smhdw])")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


class SearchError(ValueError):
    """Invalid search syntax; the message is shown to the user (Spanish)."""


@dataclass(frozen=True)
class Term:
    key: str  # canonical key (see KNOWN_KEYS) or "tag"
    value: str
    op: str = "="
    negated: bool = False
    tag: str = ""  # original tag key when key == "tag"


@dataclass
class ParsedQuery:
    terms: list[Term] = field(default_factory=list)
    text: list[str] = field(default_factory=list)

    @property
    def has_status(self) -> bool:
        """True when the query itself filters by status (then the `status` param is ignored)."""
        return any(t.key == "is" and t.value in STATUS_IS_VALUES for t in self.terms)

    @property
    def empty(self) -> bool:
        return not self.terms and not self.text


# --- tokenizer / parser -----------------------------------------------------------------------


def _read_quoted(query: str, pos: int) -> tuple[str, int]:
    """Read a `"..."` string starting at `pos` (the opening quote). Supports `\\"` and `\\\\` escapes."""
    out = []
    i = pos + 1
    while i < len(query):
        char = query[i]
        if char == "\\" and i + 1 < len(query) and query[i + 1] in '"\\':
            out.append(query[i + 1])
            i += 2
            continue
        if char == '"':
            return "".join(out), i + 1
        out.append(char)
        i += 1
    raise SearchError("Hay comillas sin cerrar en la búsqueda.")


def _read_bare(query: str, pos: int) -> tuple[str, int]:
    end = pos
    while end < len(query) and not query[end].isspace():
        end += 1
    return query[pos:end], end


def tokenize(query: str) -> list[tuple[str, str | None, str, bool]]:
    """Split into `(kind, key, value, negated)` tokens; kind is "term" or "text"."""
    tokens: list[tuple[str, str | None, str, bool]] = []
    pos, length = 0, len(query)
    while pos < length:
        if query[pos].isspace():
            pos += 1
            continue
        match = _KEY_RE.match(query, pos)
        if match:
            negated, key = match.group(1) == "!", match.group(2)
            pos = match.end()
            if pos < length and query[pos] == '"':
                value, pos = _read_quoted(query, pos)
                tokens.append(("term", key, value, negated))
                continue
            # An operator may precede a quoted value: timesSeen:>"10" is unusual but harmless.
            value, pos = _read_bare(query, pos)
            if value == "":
                tokens.append(("empty", key, "", negated))
            else:
                tokens.append(("term", key, value, negated))
        elif query[pos] == '"':
            value, pos = _read_quoted(query, pos)
            if value.strip():
                tokens.append(("text", None, value, False))
        else:
            value, pos = _read_bare(query, pos)
            tokens.append(("text", None, value, False))
    return tokens


def _split_operator(value: str) -> tuple[str, str]:
    for op in OPERATORS:
        if value.startswith(op):
            return op, value[len(op) :]
    return "=", value


def parse_query(query: str) -> ParsedQuery:
    query = (query or "").strip()
    if len(query) > MAX_QUERY_LENGTH:
        raise SearchError(f"La búsqueda es demasiado larga (máximo {MAX_QUERY_LENGTH} caracteres).")
    parsed = ParsedQuery()
    for kind, key, value, negated in tokenize(query):
        if kind == "text":
            parsed.text.append(value)
            continue
        canonical = key.lower() if key.lower() in KNOWN_KEYS else None
        if kind == "empty":
            if canonical:
                raise SearchError(f"Falta el valor de `{KNOWN_KEYS[canonical]}:`.")
            parsed.text.append(f"{'!' if negated else ''}{key}:")  # e.g. a pasted "TypeError: boom"
            continue
        if canonical is None:
            parsed.terms.append(Term("tag", value, "=", negated, tag=key))
            continue
        op = "="
        if canonical in COMPARABLE:
            op, value = _split_operator(value)
            if value == "":
                raise SearchError(f"Falta el valor de `{KNOWN_KEYS[canonical]}:`.")
        parsed.terms.append(_validate(Term(canonical, value, op, negated)))
    if len(parsed.terms) > MAX_TERMS:
        raise SearchError(f"Demasiados filtros en la búsqueda (máximo {MAX_TERMS}).")
    return parsed


def _validate(term: Term) -> Term:
    key, value = term.key, term.value
    if key == "is":
        value = value.lower()
        if value not in IS_VALUES:
            options = ", ".join(sorted(IS_VALUES))
            raise SearchError(f"Valor desconocido para `is:`: «{term.value}». Usa uno de: {options}.")
    elif key == "assigned":
        value = value.lower()
    elif key == "level":
        value = value.lower()
        if value == "warn":
            value = "warning"
        if value not in LEVEL_RANK:
            raise SearchError(f"Nivel desconocido: «{term.value}». Usa uno de: {', '.join(LEVELS)}.")
    elif key == "timesseen":
        if not value.isdigit():
            raise SearchError("`timesSeen` necesita un número entero, por ejemplo timesSeen:>10.")
    elif key in DATE_KEYS:
        _parse_when(term.value, term.op, KNOWN_KEYS[key])  # validates
    return Term(key, value, term.op, term.negated, term.tag)


# --- dates ------------------------------------------------------------------------------------


def _parse_when(value: str, op: str, label: str, now: datetime | None = None) -> list[tuple[str, datetime]]:
    """Lookups (`gte`, `lt`, ...) for a date term: `-24h` (within), `+7d` (older than) or a date / date-time."""
    now = now or timezone.now()
    relative = _RELATIVE_RE.fullmatch(value)
    if relative:
        if op != "=":
            raise SearchError(f"Usa `{label}:-24h` (reciente) o `{label}:+24h` (más antiguo), sin operadores.")
        sign, amount, unit = relative.groups()
        moment = now - timedelta(**{_UNITS[unit]: int(amount)})
        return [("lt", moment)] if sign == "+" else [("gte", moment)]
    try:
        if len(value) == 10:
            day = date.fromisoformat(value)
            start = datetime(day.year, day.month, day.day, tzinfo=UTC)
            end = start + timedelta(days=1)
            return {
                "=": [("gte", start), ("lt", end)],
                ">": [("gte", end)],
                ">=": [("gte", start)],
                "<": [("lt", start)],
                "<=": [("lt", end)],
            }[op]
        moment = datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise SearchError(
            f"Fecha inválida en `{label}:` («{value}»). Usa -24h, +7d o una fecha como 2026-01-31."
        ) from None
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=UTC)
    if op == "=":
        raise SearchError(f"Usa >, >=, < o <= para comparar `{label}:` con una fecha y hora.")
    return [({">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}[op], moment)]


# --- query building ---------------------------------------------------------------------------


def _wildcard_regex(value: str) -> str:
    """`a*b` -> `^a.*b$`, escaping regex metacharacters (portable between PostgreSQL and SQLite)."""
    parts = [re.sub(r"([\\.^$|?+()\[\]{}\-])", r"\\\1", part) for part in value.split("*")]
    return "^" + ".*".join(parts) + "$"


def _has_wildcard(value: str) -> bool:
    return "*" in value


class TagMatches(Func):
    """True when the event's `tags` (JSON list of `[key, value]` pairs) contains `key` with a matching value."""

    output_field = BooleanField()

    def __init__(self, key: str, value: str, regex: bool = False):
        super().__init__(F("tags"))
        self.tag_key, self.tag_value, self.regex = key, value, regex

    def as_sql(self, compiler, connection, **extra_context):
        column, params = compiler.compile(self.source_expressions[0])
        if connection.vendor == "postgresql":
            if self.regex:
                sql = (
                    f"EXISTS (SELECT 1 FROM jsonb_array_elements({column}) AS wt(pair) "
                    "WHERE jsonb_typeof(wt.pair) = 'array' AND wt.pair->>0 = %s AND wt.pair->>1 ~ %s)"
                )
                return sql, [*params, self.tag_key, self.tag_value]
            return f"({column} @> %s::jsonb)", [*params, json.dumps([[self.tag_key, self.tag_value]])]
        if connection.vendor == "sqlite":
            compare = "REGEXP" if self.regex else "="
            sql = (
                f"EXISTS (SELECT 1 FROM json_each({column}) AS wt "
                f"WHERE json_extract(wt.value, '$[0]') = %s AND json_extract(wt.value, '$[1]') {compare} %s)"
            )
            return sql, [*params, self.tag_key, self.tag_value]
        raise NotImplementedError(f"tag search is not supported on {connection.vendor}")


# The HTTP method of the request an event happened in (`request.method`), upper case.
METHOD_ANNOTATION = {"_http_method": Upper(Cast(KT("data__request__method"), output_field=CharField()))}


def _event_condition(term: Term) -> tuple[dict, Q]:
    """(annotations, Q) over `Event` for an event-level term."""
    value, wildcard = term.value, _has_wildcard(term.value)
    if term.key in ("environment", "release"):
        lookup = f"{term.key}__regex" if wildcard else term.key
        return {}, Q(**{lookup: _wildcard_regex(value) if wildcard else value})
    if term.key in USER_FIELDS:
        alias = f"_user_{USER_FIELDS[term.key]}"
        annotation = {alias: Cast(KT(f"data__user__{USER_FIELDS[term.key]}"), output_field=CharField())}
        lookup = f"{alias}__regex" if wildcard else alias
        return annotation, Q(**{lookup: _wildcard_regex(value) if wildcard else value})
    if term.key in ("http.method", "method"):
        return dict(METHOD_ANNOTATION), Q(_http_method=value.upper())
    # Arbitrary tag.
    return {}, Q(TagMatches(term.tag, _wildcard_regex(value) if wildcard else value, regex=wildcard))


def _issue_condition(term: Term, user) -> Q:
    key, value = term.key, term.value
    if key == "is":
        if value in STATUS_IS_VALUES:
            return Q(status=value)
        if value == "assigned":
            return Q(assigned_to__isnull=False)
        if value == "unassigned":
            return Q(assigned_to__isnull=True)
        if value == "bookmarked":
            return Q(Exists(IssueBookmark.objects.filter(issue=OuterRef("pk"), user=user)))
        return Q(Exists(IssueSubscription.objects.filter(issue=OuterRef("pk"), user=user, active=True)))
    if key == "assigned":
        if value == "me":
            return Q(assigned_to=user)
        if value == "none":
            return Q(assigned_to__isnull=True)
        return Q(assigned_to__email=value)
    if key == "level":
        rank = LEVEL_RANK[value]
        allowed = [name for name, r in LEVEL_RANK.items() if _compare(r, term.op, rank)]
        return Q(level__in=allowed)
    if key == "timesseen":
        lookup = {"=": "", ">": "__gt", ">=": "__gte", "<": "__lt", "<=": "__lte"}[term.op]
        return Q(**{f"times_seen{lookup}": int(value)})
    if key in DATE_KEYS:
        column = DATE_KEYS[key]
        q = Q()
        for lookup, moment in _parse_when(value, term.op, KNOWN_KEYS[key]):
            q &= Q(**{f"{column}__{lookup}": moment})
        return q
    if key == "message":
        return _text_condition(value)
    raise AssertionError(key)


def _compare(a: int, op: str, b: int) -> bool:
    return {"=": a == b, ">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]


def _text_condition(text: str) -> Q:
    if _has_wildcard(text):
        pattern = _wildcard_regex(text)[1:-1]  # unanchored: contains
        return Q(title__iregex=pattern) | Q(culprit__iregex=pattern)
    return Q(title__icontains=text) | Q(culprit__icontains=text)


EVENT_KEYS = {"environment", "release", "tag", "http.method", "method", *USER_FIELDS}


def issue_filter(parsed: ParsedQuery, *, project, user, short_id_of=None, event_q: Q | None = None) -> Q:
    """Build the `Issue` filter for a parsed query.

    `short_id_of(text) -> int | None` recognizes short ids among free-text words; `event_q` adds conditions
    (explicit `environment` / `release` params) that must hold on the same event as the positive event terms.
    """
    q = Q()
    for term in parsed.terms:
        if term.key in EVENT_KEYS:
            continue
        condition = _issue_condition(term, user)
        q &= ~condition if term.negated else condition

    # Positive event-level terms: one event must satisfy all of them (plus the explicit params).
    annotations: dict = {}
    positive = event_q or Q()
    for term in parsed.terms:
        if term.key in EVENT_KEYS and not term.negated:
            extra, condition = _event_condition(term)
            annotations.update(extra)
            positive &= condition
    if positive:
        events = Event.objects.filter(project=project, issue=OuterRef("pk"))
        if annotations:
            events = events.annotate(**annotations)
        q &= Q(Exists(events.filter(positive)))
    # Negated event-level terms: no event of the issue matches.
    for term in parsed.terms:
        if term.key in EVENT_KEYS and term.negated:
            extra, condition = _event_condition(term)
            events = Event.objects.filter(project=project, issue=OuterRef("pk"))
            if extra:
                events = events.annotate(**extra)
            q &= ~Q(Exists(events.filter(condition)))

    words, short_ids = [], []
    for word in parsed.text:
        number = short_id_of(word) if short_id_of else None
        if number is not None:
            short_ids.append(number)
        else:
            words.append(word)
    if short_ids:
        q &= Q(short_id__in=short_ids)
    if words:
        q &= _text_condition(" ".join(words))
    return q


def single_short_id(parsed: ParsedQuery, short_id_of) -> int | None:
    """The short id when the whole query is just one (e.g. `BACKEND-1A`): it bypasses every other filter."""
    if parsed.terms or len(parsed.text) != 1:
        return None
    return short_id_of(parsed.text[0])
