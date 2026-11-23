"""Text lookups for log bodies that behave the same on PostgreSQL and SQLite.

- `logs_contains`: case-sensitive substring (LogQL `|=`). Django's `contains` is case-insensitive on SQLite, so
  SQLite uses `instr()`. PostgreSQL uses `UPPER(body) LIKE UPPER(pattern) AND body LIKE pattern`: the first
  condition can use the `UPPER(body) gin_trgm_ops` trigram index (migration 0002), the second makes it exact.
- `logs_regex`: unanchored regex (LogQL `|~`). PostgreSQL `~` (searches are bounded by `statement_timeout`);
  SQLite calls `warden_logs_regexp()`, a Python function using the `regex` module with a per-call timeout.
- Django's `icontains` already uses `UPPER(...) LIKE UPPER(...)` on PostgreSQL (same trigram index).
"""

import regex
from django.db.backends.signals import connection_created
from django.db.models import Lookup, TextField

SQLITE_REGEX_TIMEOUT = 0.05
_compiled: dict[str, object] = {}


def _like_pattern(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class LogsContains(Lookup):
    lookup_name = "logs_contains"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        value = self.rhs
        if connection.vendor == "postgresql":
            pattern = _like_pattern(value)
            return f"(UPPER({lhs}::text) LIKE UPPER(%s) AND {lhs} LIKE %s)", [
                *lhs_params,
                pattern,
                *lhs_params,
                pattern,
            ]
        if connection.vendor == "sqlite":
            return f"instr({lhs}, %s) > 0", [*lhs_params, value]
        return f"{lhs} LIKE %s", [*lhs_params, _like_pattern(value)]


class LogsRegex(Lookup):
    lookup_name = "logs_regex"

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        if connection.vendor == "postgresql":
            return f"{lhs} ~ %s", [*lhs_params, self.rhs]
        if connection.vendor == "sqlite":
            return f"warden_logs_regexp(%s, {lhs})", [self.rhs, *lhs_params]
        return f"{lhs} REGEXP %s", [*lhs_params, self.rhs]


def _sqlite_regexp(pattern, value):
    if pattern is None or value is None:
        return 0
    compiled = _compiled.get(pattern)
    if compiled is None:
        if len(_compiled) > 256:
            _compiled.clear()
        compiled = _compiled[pattern] = regex.compile(pattern)
    return 1 if compiled.search(value, timeout=SQLITE_REGEX_TIMEOUT) else 0


def _on_connection(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        connection.connection.create_function("warden_logs_regexp", 2, _sqlite_regexp, deterministic=True)


def register() -> None:
    TextField.register_lookup(LogsContains)
    TextField.register_lookup(LogsRegex)
    connection_created.connect(_on_connection, dispatch_uid="logs.sqlite_regexp")
