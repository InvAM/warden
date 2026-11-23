"""Normalization of raw Sentry event payloads into the shape stored in `Event.data`.

The stored payload keeps Sentry's snake_case keys; the web API converts it to camelCase.
"""

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode

from issues.models import LEVELS

MAX_FRAMES = 250
MAX_EXCEPTIONS = 25
MAX_BREADCRUMBS = 100
MAX_TAGS = 100
MAX_CONTEXT_LINES = 10
FILTERED = "[Filtered]"

_LEVEL_ALIASES = {"warn": "warning", "critical": "fatal", "err": "error", "information": "info", "log": "info"}
_EVENT_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# Default server-side data scrubbing, close to Sentry's defaults.
_SENSITIVE_KEY_RE = re.compile(
    r"password|passwd|pwd|secret|api_?key|apikey|auth(?!or)|credential|private_?key|token|session|csrf|cookie|bearer",
    re.IGNORECASE,
)
_SENSITIVE_HEADERS = {
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-csrftoken",
    "proxy-authorization",
}


@dataclass
class NormalizedEvent:
    event_id: str
    timestamp: datetime
    level: str
    platform: str
    environment: str
    release: str
    message: str
    user_key: str
    tags: list[list[str]]
    data: dict = field(default_factory=dict)


# --- small helpers ----------------------------------------------------------------------------


def normalize_event_id(value) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().replace("-", "").lower()
    return candidate if _EVENT_ID_RE.match(candidate) else None


def new_event_id() -> str:
    return uuid.uuid4().hex


def _text(value, max_length: int | None = None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        return None
    else:
        text = str(value)
    if max_length is not None and len(text) > max_length:
        text = text[: max_length - 1] + "…"
    return text


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _dict(value) -> dict | None:
    return value if isinstance(value, dict) else None


def _values(value) -> list:
    """Accept `{"values": [...]}` or a bare list."""
    if isinstance(value, dict):
        value = value.get("values")
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _clean(value, depth: int = 0):
    """Make arbitrary JSON safe for storage: no NUL characters, no NaN/Infinity, bounded depth."""
    if depth > 12:
        return None
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k).replace("\x00", ""): _clean(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value]
    return value


def _scrub(value, depth: int = 0):
    """Replace values of sensitive-looking keys with "[Filtered]" (recursively)."""
    if depth > 10:
        return value
    if isinstance(value, dict):
        return {
            k: (
                FILTERED
                if isinstance(k, str) and _SENSITIVE_KEY_RE.search(k) and v not in (None, "")
                else _scrub(v, depth + 1)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub(v, depth + 1) for v in value]
    return value


def _scrub_query_string(query: str) -> str:
    try:
        pairs = parse_qsl(query, keep_blank_values=True)
    except ValueError:
        return query
    if not any(_SENSITIVE_KEY_RE.search(k) for k, _ in pairs):
        return query
    return urlencode([(k, FILTERED if _SENSITIVE_KEY_RE.search(k) else v) for k, v in pairs])


def parse_timestamp(value, now: datetime) -> datetime:
    parsed = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            parsed = None
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            parsed = datetime.fromtimestamp(float(raw), tz=UTC)
        except (OverflowError, OSError, ValueError):
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
            except ValueError:
                parsed = None
            if parsed is not None and parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
    if parsed is None:
        return now
    parsed = parsed.astimezone(UTC)
    return min(parsed, now)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def normalize_level(value) -> str:
    level = (_text(value) or "").strip().lower()
    level = _LEVEL_ALIASES.get(level, level)
    return level if level in LEVELS else "error"


# --- stack traces -----------------------------------------------------------------------------


def _context_list(value, head: bool = False) -> list[str]:
    """Context lines nearest to the frame line: the tail of pre_context, the head of post_context."""
    if not isinstance(value, list):
        return []
    lines = value[:MAX_CONTEXT_LINES] if head else value[-MAX_CONTEXT_LINES:]
    return [_text(line, 1000) or "" for line in lines]


# Frames that are never the application's own code, whatever the SDK says (browser SDKs mark
# every frame with a URL as in-app, including their own wrapper and browser extensions).
_NOT_IN_APP_PATHS = re.compile(
    r"/node_modules/|sentry-cdn\.com/|/@sentry/|^(chrome|moz|safari(-web)?)-extension://|^webpack/bootstrap"
)
_NOT_IN_APP_FUNCTIONS = {"sentryWrapped"}


def _frame_in_app(frame: dict) -> bool | None:
    in_app = frame.get("in_app")
    path = str(frame.get("abs_path") or frame.get("filename") or "")
    if _NOT_IN_APP_PATHS.search(path) or frame.get("function") in _NOT_IN_APP_FUNCTIONS:
        return False
    return in_app if isinstance(in_app, bool) else None


# Native frame fields kept (only when present) for symbolication enrichers.
_NATIVE_FRAME_KEYS = (
    "instruction_addr",
    "symbol_addr",
    "image_addr",
    "addr_mode",
    "package",
    "symbol",
    "platform",
    "trust",
)


def _native_frame_fields(frame: dict) -> dict:
    out = {}
    for key in _NATIVE_FRAME_KEYS:
        value = frame.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and key.endswith("_addr"):
            value = hex(value)
        text = _text(value, 256) if isinstance(value, (str, int)) and not isinstance(value, bool) else None
        if text:
            out[key] = text
    return out


def _normalize_debug_meta(value) -> dict | None:
    """`debug_meta.images` (source map debug ids, ProGuard UUIDs, native modules) for enrichers."""
    debug_meta = _dict(value)
    if not debug_meta:
        return None
    images = []
    for image in _values(debug_meta.get("images"))[:500]:
        cleaned = {}
        for key, val in image.items():
            if isinstance(val, (str, int, float)) and not isinstance(val, bool) and isinstance(key, str):
                cleaned[key[:64]] = _text(val, 1024) if isinstance(val, str) else val
        if cleaned:
            images.append(cleaned)
    return {"images": images} if images else None


def normalize_frame(frame: dict) -> dict:
    in_app = _frame_in_app(frame)
    return _native_frame_fields(frame) | {
        "filename": _text(frame.get("filename"), 500),
        "abs_path": _text(frame.get("abs_path"), 500),
        "module": _text(frame.get("module"), 256),
        "function": _text(frame.get("function"), 256),
        "lineno": _int(frame.get("lineno")),
        "colno": _int(frame.get("colno")),
        "in_app": in_app,
        "context_line": _text(frame.get("context_line"), 1000),
        "pre_context": _context_list(frame.get("pre_context")),
        "post_context": _context_list(frame.get("post_context"), head=True),
        "vars": _scrub(frame["vars"]) if isinstance(frame.get("vars"), dict) else None,
    }


def normalize_stacktrace(value) -> dict | None:
    stacktrace = _dict(value)
    if not stacktrace:
        return None
    frames = [normalize_frame(f) for f in stacktrace.get("frames") or [] if isinstance(f, dict)]
    if not frames:
        return None
    if len(frames) > MAX_FRAMES:
        # Keep the outermost and the innermost frames, like Sentry's trimming.
        frames = frames[:50] + frames[-(MAX_FRAMES - 50) :]
    return {"frames": frames}


def _normalize_exception(value) -> dict | None:
    values = _values(value)[-MAX_EXCEPTIONS:]
    out = []
    for exc in values:
        mechanism = _dict(exc.get("mechanism"))
        out.append(
            {
                "type": _text(exc.get("type"), 256),
                "value": _text(exc.get("value"), 8192),
                "module": _text(exc.get("module"), 256),
                "mechanism": mechanism,
                "thread_id": exc.get("thread_id") if isinstance(exc.get("thread_id"), (int, str)) else None,
                "stacktrace": normalize_stacktrace(exc.get("stacktrace")),
            }
        )
    return {"values": out} if out else None


def _normalize_threads(value) -> dict | None:
    out = []
    for thread in _values(value)[:100]:
        out.append(
            {
                "id": thread.get("id") if isinstance(thread.get("id"), (int, str)) else None,
                "name": _text(thread.get("name"), 256),
                "crashed": bool(thread.get("crashed")),
                "current": bool(thread.get("current")),
                "main": bool(thread.get("main")),
                "stacktrace": normalize_stacktrace(thread.get("stacktrace")),
            }
        )
    return {"values": out} if out else None


def _pick_thread_stacktrace(threads: dict | None, thread_id=None) -> dict | None:
    if not threads:
        return None
    candidates = [t for t in threads["values"] if t["stacktrace"]]
    if not candidates:
        return None
    for predicate in (
        lambda t: thread_id is not None and t["id"] == thread_id,
        lambda t: t["crashed"],
        lambda t: t["current"],
    ):
        for thread in candidates:
            if predicate(thread):
                return thread["stacktrace"]
    return candidates[0]["stacktrace"]


# --- message ----------------------------------------------------------------------------------


def _normalize_logentry(raw: dict) -> tuple[dict | None, str]:
    entry = _dict(raw.get("logentry")) or _dict(raw.get("sentry.interfaces.Message"))
    message_field = raw.get("message")
    if entry is None and isinstance(message_field, dict):
        entry = message_field
        message_field = None

    template = formatted = None
    params = None
    if entry:
        template = _text(entry.get("message"), 8192)
        formatted = _text(entry.get("formatted"), 8192)
        params = entry.get("params") if isinstance(entry.get("params"), (list, dict)) else None
        if not formatted and template and params:
            try:
                formatted = template % (tuple(params) if isinstance(params, list) else params)
            except (TypeError, ValueError, KeyError):
                formatted = None
    plain = _text(message_field, 8192) if isinstance(message_field, (str, int, float)) else None

    if not (template or formatted or plain):
        return None, ""
    logentry = {"message": template or plain, "formatted": formatted or plain or template, "params": params}
    text = formatted or plain or template or ""
    return logentry, text


# --- breadcrumbs / tags / user / request / contexts -------------------------------------------


def _normalize_breadcrumbs(value, now: datetime) -> list[dict]:
    out = []
    for crumb in _values(value)[-MAX_BREADCRUMBS:]:
        ts = crumb.get("timestamp")
        out.append(
            {
                "timestamp": _iso(parse_timestamp(ts, now)) if ts not in (None, "") else None,
                "type": _text(crumb.get("type"), 64) or "default",
                "category": _text(crumb.get("category"), 128),
                "level": normalize_level(crumb.get("level")) if crumb.get("level") else "info",
                "message": _text(crumb.get("message"), 8192),
                "data": _scrub(crumb["data"]) if isinstance(crumb.get("data"), dict) else None,
            }
        )
    return out


def _normalize_tags(value) -> list[list[str]]:
    pairs = []
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                pairs.append((item[0], item[1]))
    out: dict[str, str] = {}
    for key, val in pairs[:MAX_TAGS]:
        key_text = (_text(key, 32) or "").strip()
        val_text = _text(val, 200)
        if key_text and val_text is not None and val_text.strip():
            out[key_text] = val_text.strip()
    return [[k, v] for k, v in out.items()]


def _normalize_user(value, client_ip: str | None) -> dict | None:
    user = _dict(value)
    if not user:
        return None
    user = _scrub_user(dict(user))
    if user.get("ip_address") == "{{auto}}":
        if client_ip:
            user["ip_address"] = client_ip
        else:
            user.pop("ip_address")
    for key in ("id", "email", "username", "ip_address", "name"):
        if key in user:
            user[key] = _text(user[key], 256)
    user = {k: v for k, v in user.items() if v not in (None, "", {}, [])}
    return user or None


def _scrub_user(user: dict) -> dict:
    if isinstance(user.get("data"), dict):
        user["data"] = _scrub(user["data"])
    return user


def _normalize_headers(value) -> dict:
    pairs = []
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list):
        pairs = [tuple(p) for p in value if isinstance(p, (list, tuple)) and len(p) == 2]
    headers = {}
    for key, val in pairs:
        key_text = _text(key, 256)
        if not key_text:
            continue
        val_text = _text(val, 8192) or ""
        headers[key_text] = FILTERED if key_text.lower() in _SENSITIVE_HEADERS and val_text else val_text
    return headers


def _normalize_request(value) -> dict | None:
    request = _dict(value)
    if not request:
        return None
    query = request.get("query_string")
    if isinstance(query, dict):
        query = urlencode([(str(k), str(v)) for k, v in query.items()])
    elif isinstance(query, list):
        query = urlencode([tuple(map(str, p)) for p in query if isinstance(p, (list, tuple)) and len(p) == 2])
    out = {
        "url": _text(request.get("url"), 2048),
        "method": (_text(request.get("method"), 16) or "").upper() or None,
        "query_string": _scrub_query_string(query) if isinstance(query, str) and query else None,
        "fragment": _text(request.get("fragment"), 1024),
        "headers": _normalize_headers(request.get("headers")),
        "cookies": FILTERED if request.get("cookies") else None,
        "data": _scrub(request.get("data")),
        "env": _scrub(request["env"]) if isinstance(request.get("env"), dict) else None,
    }
    return {k: v for k, v in out.items() if v not in (None, "", {})}


_BROWSERS = [
    ("Edge", re.compile(r"Edg(?:e|A|iOS)?/([\d.]+)")),
    ("Opera", re.compile(r"OPR/([\d.]+)")),
    ("Samsung Internet", re.compile(r"SamsungBrowser/([\d.]+)")),
    ("Chrome", re.compile(r"(?:Chrome|CriOS)/([\d.]+)")),
    ("Firefox", re.compile(r"(?:Firefox|FxiOS)/([\d.]+)")),
    ("Safari", re.compile(r"Version/([\d.]+).*Safari/")),
]
_OSES = [
    ("Windows", re.compile(r"Windows NT ([\d.]+)")),
    ("iOS", re.compile(r"(?:iPhone|CPU) OS ([\d_]+)")),
    ("Android", re.compile(r"Android ([\d.]+)")),
    ("Mac OS X", re.compile(r"Mac OS X ([\d_.]+)")),
    ("Chrome OS", re.compile(r"CrOS \S+ ([\d.]+)")),
    ("Linux", re.compile(r"Linux()")),
]


def _contexts_from_user_agent(user_agent: str) -> dict:
    contexts = {}
    for name, regex in _BROWSERS:
        match = regex.search(user_agent)
        if match:
            contexts["browser"] = {"type": "browser", "name": name, "version": match.group(1)}
            break
    for name, regex in _OSES:
        match = regex.search(user_agent)
        if match:
            version = match.group(1).replace("_", ".")
            contexts["os"] = {"type": "os", "name": name, **({"version": version} if version else {})}
            break
    return contexts


def _normalize_contexts(value, request: dict | None) -> dict:
    contexts = {k: v for k, v in (_dict(value) or {}).items() if isinstance(v, dict)}
    user_agent = None
    if request:
        for key, val in request.get("headers", {}).items():
            if key.lower() == "user-agent":
                user_agent = val
    if user_agent and ("browser" not in contexts or "os" not in contexts):
        for key, ctx in _contexts_from_user_agent(user_agent).items():
            contexts.setdefault(key, ctx)
    return contexts


def _user_key(user: dict | None) -> str:
    if not user:
        return ""
    for key in ("id", "email", "username", "ip_address"):
        if user.get(key):
            return f"{key}:{user[key]}"[:200]
    return ""


# --- entry point ------------------------------------------------------------------------------


def normalize_event(raw: dict, *, event_id: str, now: datetime, client_ip: str | None = None) -> NormalizedEvent:
    timestamp = parse_timestamp(raw.get("timestamp"), now)
    level = normalize_level(raw.get("level")) if raw.get("level") else "error"
    platform = (_text(raw.get("platform"), 32) or "other").strip().lower() or "other"
    environment = (_text(raw.get("environment"), 64) or "").strip() or "production"
    release = (_text(raw.get("release"), 250) or "").strip()
    server_name = _text(raw.get("server_name"), 200)
    transaction = _text(raw.get("transaction"), 200)

    exception = _normalize_exception(raw.get("exception"))
    threads = _normalize_threads(raw.get("threads"))
    if exception:
        main = exception["values"][-1]
        if not main["stacktrace"]:
            main["stacktrace"] = _pick_thread_stacktrace(threads, main.get("thread_id"))

    logentry, message = _normalize_logentry(raw)
    request = _normalize_request(raw.get("request"))
    contexts = _normalize_contexts(raw.get("contexts"), request)
    user = _normalize_user(raw.get("user"), client_ip)

    fingerprint = raw.get("fingerprint")
    if isinstance(fingerprint, list):
        fingerprint = [_text(part, 512) for part in fingerprint[:64] if _text(part) is not None]
    fingerprint = fingerprint or None

    tags = _normalize_tags(raw.get("tags"))
    implicit = {"environment": environment, "level": level}
    if release:
        implicit["release"] = release
    if server_name:
        implicit["server_name"] = server_name
    if transaction:
        implicit["transaction"] = transaction
    for ctx in ("browser", "os", "runtime"):
        name = _text((contexts.get(ctx) or {}).get("name"), 200)
        if name:
            implicit[ctx] = name
    tags = [[k, v] for k, v in tags if k not in implicit] + [[k, v] for k, v in implicit.items()]

    sdk = _dict(raw.get("sdk"))
    data = {
        "event_id": event_id,
        "timestamp": _iso(timestamp),
        "level": level,
        "platform": platform,
        "logger": _text(raw.get("logger"), 64),
        "environment": environment,
        "release": release or None,
        "dist": _text(raw.get("dist"), 64),
        "server_name": server_name,
        "transaction": transaction,
        "message": message or None,
        "logentry": logentry,
        "exception": exception,
        "threads": threads,
        "breadcrumbs": _normalize_breadcrumbs(raw.get("breadcrumbs"), now),
        "tags": tags,
        "user": user,
        "request": request,
        "contexts": contexts,
        "sdk": {k: sdk[k] for k in ("name", "version", "integrations", "packages") if k in sdk} if sdk else None,
        "extra": _scrub(_dict(raw.get("extra")) or {}),
        "modules": _dict(raw.get("modules")),
        "fingerprint": fingerprint,
    }
    debug_meta = _normalize_debug_meta(raw.get("debug_meta"))
    if debug_meta:
        data["debug_meta"] = debug_meta
    data = _clean(data)
    return NormalizedEvent(
        event_id=event_id,
        timestamp=timestamp,
        level=level,
        platform=platform,
        environment=environment,
        release=release,
        message=data["message"] or "",
        user_key=_user_key(data["user"]),
        tags=data["tags"],
        data=data,
    )
