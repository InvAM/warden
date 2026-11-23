"""A LogQL subset: log queries (no metric queries).

    query        := selector stage*
    selector     := "{" [ matcher ("," matcher)* ] "}"
    matcher      := label ("=" | "!=" | "=~" | "!~") string
    stage        := line_filter | "|" parser | "|" label_filter
    line_filter  := ("|=" | "!=" | "|~" | "!~") string ("or" string)*
    parser       := "json" | "logfmt"
    label_filter := label ("=" | "!=" | "=~" | "!~" | ">" | ">=" | "<" | "<=" | "==") (string | number)
                    (("and" | ",") label_filter)*

Strings are double-quoted (Go escapes) or `back-quoted` (raw). Regexes are fully anchored for matchers and
label filters (like Prometheus/Loki) and unanchored for line filters. Errors raise `LogQLError` with a Spanish
message.
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache

import regex


class LogQLError(ValueError):
    pass


@dataclass(frozen=True)
class Matcher:
    name: str
    op: str  # = != =~ !~
    value: str


@dataclass(frozen=True)
class LineFilter:
    op: str  # |= != |~ !~
    values: tuple[str, ...]  # several with `or`


@dataclass(frozen=True)
class LabelFilter:
    name: str
    op: str  # = != =~ !~ > >= < <=
    value: str | float


@dataclass
class Query:
    matchers: list[Matcher] = field(default_factory=list)
    line_filters: list[LineFilter] = field(default_factory=list)
    # Stages in order: ("json" | "logfmt", None) or ("filter", [LabelFilter, ...] all of which must hold).
    stages: list[tuple[str, list[LabelFilter] | None]] = field(default_factory=list)

    @property
    def parsers(self) -> list[str]:
        return [kind for kind, _ in self.stages if kind in ("json", "logfmt")]

    @property
    def label_filters(self) -> list[LabelFilter]:
        return [f for kind, filters in self.stages if kind == "filter" for f in filters or []]

    @property
    def needs_python(self) -> bool:
        return bool(self.stages)


_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<str>"(?:[^"\\]|\\.)*")
  | (?P<raw>`[^`]*`)
  | (?P<op>\|=|\|~|!=|!~|=~|==|>=|<=|=|>|<|\||\{|\}|,|\(|\))
  | (?P<num>-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:ms|s|m|h|d|b|kb|mb|gb|KB|MB|GB)?)
  | (?P<ident>[a-zA-Z_][a-zA-Z0-9_.]*)
    """,
    re.VERBOSE,
)
METRIC_FUNCTIONS = {
    "rate",
    "count_over_time",
    "bytes_over_time",
    "bytes_rate",
    "sum",
    "avg",
    "min",
    "max",
    "topk",
    "bottomk",
    "sum_over_time",
    "avg_over_time",
    "quantile_over_time",
    "absent_over_time",
    "count",
    "stddev",
    "sort",
    "vector",
}
UNSUPPORTED_STAGES = {
    "line_format",
    "label_format",
    "pattern",
    "regexp",
    "unpack",
    "decolorize",
    "drop",
    "keep",
    "unwrap",
    "distinct",
}
MAX_QUERY_LENGTH = 4000
_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'"}


def _unquote(token: str) -> str:
    if token.startswith("`"):
        return token[1:-1]
    body = token[1:-1]
    if "\\" not in body:
        return body
    return re.sub(r"\\(.)", lambda m: _ESC.get(m.group(1), "\\" + m.group(1)), body)


def tokenize(text: str) -> list[tuple[str, str]]:
    tokens = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match:
            raise LogQLError(f"Sintaxis no reconocida cerca de «{text[pos : pos + 20]}».")
        kind = match.lastgroup
        value = match.group()
        pos = match.end()
        if kind == "ws":
            continue
        if kind in ("str", "raw"):
            tokens.append(("str", _unquote(value)))
        else:
            tokens.append((kind, value))
    return tokens


# Seconds one Python-side regex match may take (user regexes can never hang a request).
REGEX_TIMEOUT = 0.05


@lru_cache(maxsize=256)
def compiled(pattern: str):
    try:
        return regex.compile(pattern)
    except regex.error as exc:
        raise LogQLError(f"Expresión regular inválida «{pattern[:60]}»: {exc}") from None


def _check_regex(pattern: str) -> None:
    compiled(pattern)


def regex_search(pattern: str, text: str, full: bool = False) -> bool:
    try:
        method = compiled(pattern).fullmatch if full else compiled(pattern).search
        return method(text, timeout=REGEX_TIMEOUT) is not None
    except TimeoutError:
        raise LogQLError(f"La expresión regular «{pattern[:60]}» tardó demasiado; simplifícala.") from None


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0):
        index = self.pos + offset
        return self.tokens[index] if index < len(self.tokens) else (None, None)

    def take(self):
        token = self.peek()
        self.pos += 1
        return token

    def expect(self, kind: str, value: str | None = None, what: str = ""):
        tkind, tvalue = self.take()
        if tkind != kind or (value is not None and tvalue != value):
            shown = tvalue if tvalue is not None else "fin de la consulta"
            raise LogQLError(f"Se esperaba {what or value or kind} y se encontró «{shown}».")
        return tvalue

    def string(self, what: str) -> str:
        kind, value = self.take()
        if kind != "str":
            shown = value if value is not None else "fin de la consulta"
            raise LogQLError(f"Se esperaba un texto entre comillas para {what} y se encontró «{shown}».")
        return value

    def parse(self) -> Query:
        query = Query()
        kind, value = self.peek()
        if kind == "ident" and value in METRIC_FUNCTIONS:
            raise LogQLError(
                "Las consultas de métricas (rate, count_over_time, sum…) no están soportadas; "
                'usa una consulta de logs como {app="api"} |= "error".'
            )
        if kind == "op" and value == "{":
            query.matchers = self.selector()
        elif kind is not None:
            raise LogQLError('La consulta debe empezar con un selector de streams, por ejemplo {app="api"}.')
        while self.peek()[0] is not None:
            self.stage(query)
        return query

    def selector(self) -> list[Matcher]:
        self.expect("op", "{")
        matchers = []
        if self.peek() == ("op", "}"):
            self.take()
            return matchers
        while True:
            kind, name = self.take()
            if kind != "ident":
                raise LogQLError(f"Nombre de etiqueta inválido en el selector: «{name}».")
            op_kind, op = self.take()
            if op_kind != "op" or op not in ("=", "!=", "=~", "!~"):
                raise LogQLError(f"Operador inválido para la etiqueta «{name}» (usa =, !=, =~ o !~).")
            value = self.string(f"la etiqueta «{name}»")
            if op in ("=~", "!~"):
                _check_regex(value)
            matchers.append(Matcher(name, op, value))
            kind, value = self.take()
            if (kind, value) == ("op", "}"):
                return matchers
            if (kind, value) != ("op", ","):
                raise LogQLError("Falta «,» o «}» en el selector de streams.")

    def stage(self, query: Query) -> None:
        kind, value = self.take()
        if kind == "op" and value in ("|=", "!=", "|~", "!~"):
            values = [self.string("el filtro de línea")]
            while self.peek() == ("ident", "or"):
                self.take()
                values.append(self.string("el filtro de línea"))
            if value in ("|~", "!~"):
                for pattern in values:
                    _check_regex(pattern)
            query.line_filters.append(LineFilter(value, tuple(values)))
            return
        if (kind, value) != ("op", "|"):
            raise LogQLError(f"Se esperaba un filtro (|=, !=, |~, !~) o una etapa «| …» y se encontró «{value}».")
        kind, value = self.peek()
        if kind == "ident" and value in ("json", "logfmt"):
            self.take()
            if self.peek()[0] == "ident" and self.peek(1) == ("op", "="):
                raise LogQLError(f"Los parámetros de «{value}» no están soportados; usa «| {value}» sin argumentos.")
            query.stages.append((value, None))
            return
        if kind == "ident" and value in UNSUPPORTED_STAGES:
            raise LogQLError(
                f"La etapa «{value}» no está soportada. Soportado: | json, | logfmt y filtros de etiqueta."
            )
        if kind == "ident":
            query.stages.append(("filter", self.label_filters()))
            return
        raise LogQLError(f"Etapa inválida después de «|»: «{value}».")

    def label_filters(self) -> list[LabelFilter]:
        filters = [self.label_filter()]
        while self.peek() in (("ident", "and"), ("op", ",")):
            self.take()
            filters.append(self.label_filter())
        if self.peek() == ("ident", "or"):
            raise LogQLError("«or» entre filtros de etiqueta no está soportado; usa varias etapas o una regex.")
        return filters

    def label_filter(self) -> LabelFilter:
        kind, name = self.take()
        if kind != "ident":
            raise LogQLError(f"Se esperaba el nombre de una etiqueta y se encontró «{name}».")
        op_kind, op = self.take()
        if op_kind != "op" or op not in ("=", "==", "!=", "=~", "!~", ">", ">=", "<", "<="):
            raise LogQLError(f"Operador inválido en el filtro de «{name}».")
        op = "=" if op == "==" else op
        kind, value = self.take()
        if kind == "str":
            if op in ("=~", "!~"):
                _check_regex(value)
            return LabelFilter(name, op, value)
        if kind == "num" and op in (">", ">=", "<", "<=", "=", "!="):
            return LabelFilter(name, op, _number(value))
        raise LogQLError(f"Valor inválido en el filtro de «{name}».")


_UNITS = {
    "ms": 0.001,
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "b": 1,
    "kb": 1e3,
    "mb": 1e6,
    "gb": 1e9,
}


def _number(text: str) -> float:
    match = re.match(r"^(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)([a-zA-Z]*)$", text)
    if not match:
        raise LogQLError(f"Número inválido: «{text}».")
    number = float(match.group(1))
    unit = match.group(2).lower()
    return number * _UNITS[unit] if unit else number


def parse(text: str) -> Query:
    text = (text or "").strip()
    if len(text) > MAX_QUERY_LENGTH:
        raise LogQLError("La consulta es demasiado larga.")
    if not text:
        return Query()
    head = re.match(r"([a-z_]+)\s*(?:by|without|\()", text)
    if head and head.group(1) in METRIC_FUNCTIONS:
        raise LogQLError(
            "Las consultas de métricas (rate, count_over_time, sum…) no están soportadas; "
            'usa una consulta de logs como {app="api"} |= "error".'
        )
    return _Parser(tokenize(text)).parse()


# --- evaluation helpers (Python side) -------------------------------------------------------------------


def match_value(op: str, actual: str | None, expected: str) -> bool:
    """Stream matcher semantics: a missing label equals ""; regexes are fully anchored."""
    actual = actual or ""
    if op == "=":
        return actual == expected
    if op == "!=":
        return actual != expected
    matched = regex_search(expected, actual, full=True)
    return matched if op == "=~" else not matched


def match_filter(flt: LabelFilter, actual) -> bool:
    if isinstance(flt.value, float):
        try:
            number = float(actual) if not isinstance(actual, bool) else None
        except (TypeError, ValueError):
            number = None
        if number is None:
            return flt.op == "!="
        return {
            "=": number == flt.value,
            "!=": number != flt.value,
            ">": number > flt.value,
            ">=": number >= flt.value,
            "<": number < flt.value,
            "<=": number <= flt.value,
        }[flt.op]
    text = "" if actual is None else (str(actual).lower() if isinstance(actual, bool) else str(actual))
    if flt.op in (">", ">=", "<", "<="):
        return {">": text > flt.value, ">=": text >= flt.value, "<": text < flt.value, "<=": text <= flt.value}[flt.op]
    return match_value(flt.op, text, flt.value)


_LOGFMT = re.compile(r'([a-zA-Z_][a-zA-Z0-9_.\-]*)=("(?:[^"\\]|\\.)*"|\S*)')


def parse_logfmt(line: str) -> dict[str, str]:
    out = {}
    for key, value in _LOGFMT.findall(line):
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = _unquote(value)
        out[key.replace(".", "_").replace("-", "_")] = value
    return out


def flatten_json(value, prefix: str = "", out: dict | None = None, depth: int = 0) -> dict:
    """`| json` without arguments: nested keys joined with `_` (like Loki)."""
    out = {} if out is None else out
    if isinstance(value, dict) and depth < 16:
        for key, inner in value.items():
            name = re.sub(r"[^a-zA-Z0-9_]", "_", str(key))
            flatten_json(inner, f"{prefix}_{name}" if prefix else name, out, depth + 1)
    elif isinstance(value, list):
        out[prefix] = _json_text(value)
    elif prefix:
        out[prefix] = value
    return out


def _json_text(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
