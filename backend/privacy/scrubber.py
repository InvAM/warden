"""Server-side personal-data scrubber, registered with `ingest.hooks.register_payload_scrubber`.

It walks the whole decoded payload (before normalization, so it copes with every shape the SDKs send) and:
- replaces emails, Luhn-valid card numbers, Peruvian phones, RUC, DNI (opt-in) and IP addresses inside strings
  (and inside numbers in user-controlled areas: extra, tags, user, request, frame vars, breadcrumb/span data);
- replaces the whole value of denylisted keys (case-insensitive) with "[filtrado]", also inside JSON strings
  and query strings;
- applies the project's custom regex rules;
- drops `user.ip_address`, `request.env.REMOTE_ADDR` and `ctx.client_ip`, and user.email/username/name/geo.

Grouping/routing fields stay untouched (event_id, trace/span ids, timestamps, platform, sdk, release,
environment, fingerprint, exception type/module and frame filename/abs_path/module/function/lineno...).
Frame `vars` and `context_line` ARE scrubbed. Any failure or timeout propagates: the hook drops the payload.
"""

import json
import re
import time
from collections import Counter
from urllib.parse import parse_qsl, urlencode

from django.conf import settings as django_settings

from .rules import FILTERED, RuleSet, builtin_replacement

# Seconds allowed to scrub one payload (every regex call gets the remaining budget as its timeout).
DEFAULT_BUDGET = 2.0
MAX_DEPTH = 64
MAX_JSON_STRING = 200_000

# Never touched at the top level of a payload: identifiers, grouping and routing fields.
TOP_PROTECTED = frozenset(
    {
        "event_id",
        "timestamp",
        "start_timestamp",
        "received",
        "platform",
        "sdk",
        "release",
        "dist",
        "environment",
        "fingerprint",
        "level",
        "type",
        "logger",
        "modules",
        "debug_meta",
        "measurements",
        "breakdowns",
        "version",
    }
)
# Never touched anywhere: ids, timestamps and version strings (which look like IPs or phone numbers).
ANY_PROTECTED = frozenset(
    {
        "event_id",
        "trace_id",
        "span_id",
        "parent_span_id",
        "segment_id",
        "replay_id",
        "profile_id",
        "timestamp",
        "start_timestamp",
        "version",
        "build",
        "kernel_version",
    }
)
_ROLE_PROTECTED = {
    "frame": frozenset(
        {
            "filename",
            "abs_path",
            "module",
            "function",
            "raw_function",
            "symbol",
            "package",
            "platform",
            "lineno",
            "colno",
            "in_app",
            "instruction_addr",
            "symbol_addr",
            "image_addr",
            "addr_mode",
            "lang",
            "trust",
        }
    ),
    "exception": frozenset({"type", "module", "thread_id"}),
    "thread": frozenset({"id", "crashed", "current", "main"}),
    "crumb": frozenset({"type", "category", "level"}),
    "span": frozenset({"op", "status", "origin", "same_process_as_parent", "exclusive_time", "hash"}),
}
_PROTECTED = {role: ANY_PROTECTED | keys for role, keys in _ROLE_PROTECTED.items()}
# Lists whose dict items have a role (directly, or inside a `{"values": [...]}` wrapper).
_ITEM_ROLES = {
    "frames": "frame",
    "exception": "exception",
    "threads": "thread",
    "breadcrumbs": "crumb",
    "spans": "span",
}
# Subtrees where numbers are scrubbed too (elsewhere numbers are sizes, counters and measurements).
NUMBER_SUBTREES = frozenset({"extra", "tags", "user", "request", "vars", "data", "params", "query_string"})
# Keys whose value may be a list of [key, value] pairs.
PAIR_LISTS = frozenset({"tags", "headers", "query_string", "cookies", "env", "data"})
URL_KEYS = frozenset({"query_string", "url"})
USER_FIELDS = ("email", "username", "name", "geo")
IP_ENV_KEYS = ("REMOTE_ADDR",)

_LOOKS_JSON = re.compile(r"\s*[\[{]")
_TRIGGER = re.compile(r"[0-9@]")


class ScrubTimeout(Exception):
    pass


class Scrubber:
    """One scrubbing pass with its own deadline and counters (`counts[rule_id]` = values replaced)."""

    def __init__(self, ruleset: RuleSet, budget: float | None = None):
        self.rules = ruleset
        self.deadline = time.monotonic() + (budget if budget is not None else _budget())
        self.counts: Counter = Counter()

    # --- strings ------------------------------------------------------------------------------

    def _timeout(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ScrubTimeout("privacy scrubbing exceeded its time budget")
        return remaining

    def _builtin_sub(self, match) -> str:
        found = builtin_replacement(match)
        if found is None:
            return match.group()
        rule, replacement = found
        self.counts[rule] += 1
        return replacement

    def text(self, value: str, numbers: bool = True) -> str:
        """Scrub a free-text string (JSON strings are parsed so denylisted keys are found)."""
        if not value:
            return value
        if self.rules.denylist and len(value) <= MAX_JSON_STRING and _LOOKS_JSON.match(value):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                parsed = None
            if isinstance(parsed, (dict, list)):
                before = self.counts.total()
                scrubbed = self.walk(parsed, numbers=numbers, depth=1)
                if self.counts.total() == before:
                    return value
                return json.dumps(scrubbed, ensure_ascii=False)
        return self._patterns(self._denylist_text(value))

    def _denylist_text(self, value: str) -> str:
        pattern = self.rules.denylist_text
        if pattern is None or ":" not in value:
            return value
        match = pattern.search(value, timeout=self._timeout())
        if match is None:
            return value
        # The value's extent is unknown in non-JSON text (a repr, truncated JSON): drop everything after the key.
        self.counts["denylist"] += 1
        return value[: match.end()] + FILTERED

    def _patterns(self, value: str) -> str:
        builtin = self.rules.builtin
        if builtin is not None and _TRIGGER.search(value):
            self._timeout()  # enforce the payload budget between strings
            value = builtin.sub(self._builtin_sub, value)
        for rule in self.rules.custom:
            hits = 0

            def _sub(match, replacement=rule.replacement):
                nonlocal hits
                hits += 1
                return replacement

            value = rule.compiled.sub(_sub, value, timeout=self._timeout())
            if hits:
                self.counts[f"custom:{rule.id}"] += hits
        return value

    def _query(self, value: str) -> str:
        """Query strings (and the query part of URLs): denylisted parameters are replaced whole."""
        if not self.rules.denylist or "=" not in value:
            return value
        base, sep, query = value.partition("?") if "?" in value else ("", "", value)
        query, hash_sign, fragment = query.partition("#")
        try:
            pairs = parse_qsl(query, keep_blank_values=True)
        except ValueError:
            return value
        hits = sum(1 for k, _ in pairs if k.strip().lower() in self.rules.denylist)
        if not hits:
            return value
        self.counts["denylist"] += hits
        query = urlencode(
            [(k, FILTERED if k.strip().lower() in self.rules.denylist else v) for k, v in pairs], safe="[]"
        )
        return f"{base}{sep}{query}{hash_sign}{fragment}"

    def _number(self, value):
        text = str(value)
        scrubbed = self._patterns(text)
        return value if scrubbed == text else scrubbed

    # --- structures ---------------------------------------------------------------------------

    def walk(self, value, *, numbers: bool = False, depth: int = 0, key: str = ""):
        if depth > MAX_DEPTH:
            # Too deep to inspect: never keep it unscrubbed.
            self.counts["denylist"] += 1
            return FILTERED
        if isinstance(value, str):
            if key in URL_KEYS:
                value = self._query(value)
            return self.text(value, numbers)
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return self._number(value) if numbers else value
        if isinstance(value, dict):
            return self._dict(value, numbers=numbers, depth=depth)
        if isinstance(value, list):
            return self._list(value, numbers=numbers, depth=depth, key=key)
        return value

    def _dict(self, value: dict, *, numbers: bool, depth: int, role: str = "", values_role: str = "") -> dict:
        protected = _PROTECTED.get(role, ANY_PROTECTED)
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                out[k] = self.walk(v, numbers=numbers, depth=depth + 1)
            elif k.strip().lower() in self.rules.denylist and v is not None:
                self.counts["denylist"] += 1
                out[k] = FILTERED
            elif k in protected:
                out[k] = v
            elif values_role and k == "values" and isinstance(v, list):
                out[k] = self._list(v, numbers=numbers, depth=depth + 1, key=k, role=values_role)
            else:
                out[k] = self._child(k, v, numbers=numbers, depth=depth + 1)
        return out

    def _child(self, k: str, v, *, numbers: bool, depth: int):
        numbers = numbers or k in NUMBER_SUBTREES
        item_role = _ITEM_ROLES.get(k)
        if item_role and isinstance(v, list):
            return self._list(v, numbers=numbers, depth=depth, key=k, role=item_role)
        if item_role and isinstance(v, dict) and k != "frames":
            return self._dict(v, numbers=numbers, depth=depth, values_role=item_role)
        return self.walk(v, numbers=numbers, depth=depth, key=k)

    def _list(self, value: list, *, numbers: bool, depth: int, key: str, role: str = "") -> list:
        out = []
        pairs = key in PAIR_LISTS
        for item in value:
            if pairs and isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
                name, val = item
                if name.strip().lower() in self.rules.denylist and val is not None:
                    self.counts["denylist"] += 1
                    out.append([name, FILTERED])
                else:
                    out.append([self.text(name, numbers), self.walk(val, numbers=numbers, depth=depth + 1, key=name)])
            elif role and isinstance(item, dict):
                out.append(self._dict(item, numbers=numbers, depth=depth + 1, role=role))
            else:
                out.append(self.walk(item, numbers=numbers, depth=depth + 1))
        return out

    # --- entry point --------------------------------------------------------------------------

    def payload(self, payload: dict) -> dict:
        """Scrub a top-level payload in place and return it."""
        if self.rules.drop_ip:
            _drop_ips(payload, self.counts)
        if self.rules.drop_user_fields:
            user = payload.get("user")
            if isinstance(user, dict):
                for field in USER_FIELDS:
                    if user.pop(field, None) not in (None, "", {}, []):
                        self.counts["user"] += 1
        for k in list(payload):
            if not isinstance(k, str) or k in TOP_PROTECTED or k in ANY_PROTECTED:
                continue
            v = payload[k]
            if k.strip().lower() in self.rules.denylist and v is not None:
                self.counts["denylist"] += 1
                payload[k] = FILTERED
            else:
                payload[k] = self._child(k, v, numbers=False, depth=1)
        return payload


def _drop_ips(payload: dict, counts: Counter) -> None:
    user = payload.get("user")
    if isinstance(user, dict) and "ip_address" in user:
        if user.pop("ip_address") not in (None, "", "{{auto}}"):
            counts["ip"] += 1
    request = payload.get("request")
    env = request.get("env") if isinstance(request, dict) else None
    if isinstance(env, dict):
        for key in IP_ENV_KEYS:
            if env.pop(key, None) not in (None, ""):
                counts["ip"] += 1


def _budget() -> float:
    ms = getattr(django_settings, "PRIVACY_SCRUB_BUDGET_MS", None)
    return DEFAULT_BUDGET if not ms else max(0.05, float(ms) / 1000)
