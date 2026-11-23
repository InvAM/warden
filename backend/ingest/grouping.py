"""Grouping: fingerprint hash, title, culprit and issue metadata for a normalized event."""

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

TITLE_MAX = 200
UNLABELED = "<unlabeled event>"
_DEFAULT_PLACEHOLDERS = {"{{ default }}", "{{default}}"}

_URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
# `main.3f2a1b.js`, `chunk.4f9a8c7d.chunk.js`, `index-DiwrgTda.js`, `app_8f2d1c9a.mjs`.
_HASH_SEGMENT_RE = re.compile(r"[.\-_]([A-Za-z0-9]{6,32})(?=\.)")


@dataclass
class Grouping:
    hash: str
    title: str
    culprit: str
    metadata: dict


def _looks_like_hash(token: str) -> bool:
    if re.fullmatch(r"[0-9a-f]{6,}", token) and re.search(r"\d", token):
        return True
    # Vite/rollup style base64-ish hashes: exactly 8 chars mixing case and/or digits.
    return len(token) == 8 and bool(re.search(r"[A-Z]", token)) and bool(re.search(r"[a-z0-9]", token))


def normalize_filename(filename: str | None) -> str:
    if not filename:
        return ""
    name = filename.split("?", 1)[0].split("#", 1)[0]
    if _URL_RE.match(name):
        name = urlsplit(name).path or name
    directory, slash, base = name.rpartition("/")
    base = _HASH_SEGMENT_RE.sub(lambda m: "" if _looks_like_hash(m.group(1)) else m.group(0), base)
    return f"{directory}{slash}{base}"


def _clean_filename(filename: str | None) -> str:
    return (filename or "").split("?", 1)[0].split("#", 1)[0]


def _first_line(text: str | None) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _truncate(text: str, limit: int = TITLE_MAX) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _frames(stacktrace: dict | None) -> list[dict]:
    return (stacktrace or {}).get("frames") or []


def _relevant_frames(frames: list[dict]) -> list[dict]:
    in_app = [f for f in frames if f.get("in_app")]
    return in_app or frames


def main_exception(data: dict) -> dict | None:
    values = (data.get("exception") or {}).get("values") or []
    return values[-1] if values else None


def event_frames(data: dict) -> list[dict]:
    """Frames that describe where the event happened (main exception, else a thread)."""
    exc = main_exception(data)
    if exc and _frames(exc.get("stacktrace")):
        return _frames(exc["stacktrace"])
    threads = (data.get("threads") or {}).get("values") or []
    for predicate in (lambda t: t.get("crashed"), lambda t: t.get("current"), lambda t: True):
        for thread in threads:
            if predicate(thread) and _frames(thread.get("stacktrace")):
                return _frames(thread["stacktrace"])
    return []


def _frame_label(frame: dict) -> str:
    location = frame.get("module") or _clean_filename(frame.get("filename") or frame.get("abs_path"))
    function = frame.get("function")
    if location and function:
        return f"{location} in {function}"
    return location or function or ""


def compute_title(data: dict) -> str:
    exc = main_exception(data)
    if exc:
        exc_type = exc.get("type") or ""
        value = _first_line(exc.get("value"))
        if exc_type and value:
            return _truncate(f"{exc_type}: {value}")
        if exc_type or value:
            return _truncate(exc_type or value)
    message = _first_line(data.get("message"))
    if message:
        return _truncate(message)
    return UNLABELED


def compute_culprit(data: dict) -> str:
    if data.get("transaction"):
        return _truncate(data["transaction"])
    frames = _relevant_frames(event_frames(data))
    return _truncate(_frame_label(frames[-1])) if frames else ""


def compute_metadata(data: dict, title: str) -> dict:
    exc = main_exception(data)
    frames = _relevant_frames(event_frames(data))
    frame = frames[-1] if frames else {}
    filename = frame.get("filename") or frame.get("abs_path") or frame.get("module")
    if exc:
        return {
            "type": exc.get("type"),
            "value": _truncate(exc.get("value") or "", 1000) or None,
            "filename": _clean_filename(filename) or None,
            "function": frame.get("function"),
        }
    return {
        "type": None,
        "value": _truncate(data.get("message") or title, 1000),
        "filename": _clean_filename(filename) or None,
        "function": frame.get("function"),
    }


def default_components(data: dict, title: str) -> list[str]:
    values = (data.get("exception") or {}).get("values") or []
    components: list[str] = []
    for exc in values:
        frames = _relevant_frames(_frames(exc.get("stacktrace")))
        components.append(f"type:{exc.get('type') or ''}")
        if frames:
            for frame in frames:
                location = frame.get("module") or normalize_filename(frame.get("filename") or frame.get("abs_path"))
                components.append(f"frame:{location}:{frame.get('function') or ''}")
        else:
            components.append(f"value:{exc.get('value') or ''}")
    if values and any(c != "type:" and c != "value:" for c in components):
        return components

    logentry = data.get("logentry") or {}
    message = logentry.get("message") or data.get("message") or logentry.get("formatted")
    if message:
        return [f"message:{message}"]
    return [f"title:{title}"]


def _variable(name: str, data: dict) -> str | None:
    exc = main_exception(data) or {}
    variables = {
        "transaction": data.get("transaction"),
        "type": exc.get("type"),
        "error.type": exc.get("type"),
        "value": exc.get("value"),
        "error.value": exc.get("value"),
        "message": data.get("message"),
        "level": data.get("level"),
        "logger": data.get("logger"),
    }
    return variables.get(name)


def fingerprint_components(data: dict, title: str) -> list[str]:
    custom = data.get("fingerprint")
    defaults = default_components(data, title)
    if not custom:
        return defaults
    components: list[str] = []
    for part in custom:
        if part.strip() in _DEFAULT_PLACEHOLDERS:
            components.extend(defaults)
            continue
        match = re.fullmatch(r"\{\{\s*([\w.]+)\s*\}\}", part.strip())
        if match:
            components.append(f"var:{match.group(1)}:{_variable(match.group(1), data) or ''}")
        else:
            components.append(f"custom:{part}")
    return components


def compute_grouping(data: dict) -> Grouping:
    title = compute_title(data)
    components = fingerprint_components(data, title)
    digest = hashlib.sha1("\n".join(components).encode("utf-8"), usedforsecurity=False).hexdigest()
    return Grouping(hash=digest, title=title, culprit=compute_culprit(data), metadata=compute_metadata(data, title))
