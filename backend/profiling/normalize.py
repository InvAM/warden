"""Parse and normalize Sentry profiling payloads.

Supported formats (both use the "sample format": `profile.frames`, `profile.stacks`, `profile.samples`,
`profile.thread_metadata`; stacks list frame indexes from the leaf (innermost) frame to the root):

- `profile` items, sample format **v1** (transaction profiling: Python, Node `@sentry/profiling-node`, browser
  JS, Cocoa, ...): samples carry `elapsed_since_start_ns` relative to `timestamp`; metadata `transactions[]`
  (or the older singular `transaction`) with `id`, `name`, `trace_id`, `active_thread_id`, `relative_end_ns`.
- `profile_chunk` items, **v2** (continuous profiling): `profiler_id`, `chunk_id`, samples carry an absolute
  `timestamp` in seconds; no transaction metadata.

The legacy Android format (`sampled_profile` / base64 trace files) is not supported.

The normalized document stored as a blob (`format: 1`):

    {"format": 1, "kind", "platform", "startNs": 0,
     "frames": [{"function", "module", "package", "filename", "absPath", "lineno", "inApp", "fingerprint"}],
     "stacks": [[frame index, root -> leaf], ...],
     "samples": {"t": [ns offset from start], "s": [stack index], "h": [thread index]},
     "threads": [{"id", "name"}], "activeThreadId", "durationNs"}
"""

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ingest.grouping import normalize_filename
from ingest.normalize import normalize_event_id, normalize_frame, parse_timestamp

from . import conf


class InvalidProfile(Exception):
    """The payload is not a usable profile (`reason` is a short Spanish message)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class NormalizedProfile:
    kind: str  # "transaction" | "chunk"
    profile_id: str
    platform: str
    timestamp: datetime
    duration_ns: int
    environment: str = ""
    release: str = ""
    transaction_name: str = ""
    transaction_id: str = ""
    trace_id: str = ""
    profiler_id: str = ""
    active_thread_id: str = ""
    sdk_name: str = ""
    sdk_version: str = ""
    runtime: str = ""
    os: str = ""
    device_arch: str = ""
    truncated: bool = False
    frames: list[dict] = field(default_factory=list)
    stacks: list[list[int]] = field(default_factory=list)
    sample_t: list[int] = field(default_factory=list)
    sample_s: list[int] = field(default_factory=list)
    sample_h: list[int] = field(default_factory=list)
    threads: list[dict] = field(default_factory=list)

    @property
    def sample_count(self) -> int:
        return len(self.sample_t)

    def document(self) -> dict:
        return {
            "format": 1,
            "kind": self.kind,
            "platform": self.platform,
            "frames": self.frames,
            "stacks": self.stacks,
            "samples": {"t": self.sample_t, "s": self.sample_s, "h": self.sample_h},
            "threads": self.threads,
            "activeThreadId": self.active_thread_id,
            "durationNs": self.duration_ns,
        }


# --- small coercions -----------------------------------------------------------------------------


def _text(value, max_length: int) -> str:
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    text = str(value).replace("\x00", "").strip()
    return text[: max_length - 1] + "…" if len(text) > max_length else text


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str):
        raw = value.strip()
        if raw.lstrip("-").isdigit():
            return int(raw)
        try:
            number = float(raw)
        except ValueError:
            return None
        return int(number) if math.isfinite(number) else None
    return None


def _float(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _hex_id(value) -> str:
    return normalize_event_id(value) or ""


# --- frames --------------------------------------------------------------------------------------

_NODE_MODULES_RE = re.compile(r"/node_modules/((?:@[^/]+/)?[^/]+)/")
_PY_LIBRARY_RE = re.compile(r"/(site-packages|dist-packages)/|/lib/python\d", re.IGNORECASE)


def _slashes(path: str) -> str:
    return path.replace("\\", "/")


def frame_fingerprint(function: str, package: str) -> str:
    return hashlib.sha1(f"{package}\x00{function}".encode()).hexdigest()[:16]


def _guess_in_app(platform: str, frame: dict, path: str) -> bool:
    """Fallback when neither the SDK nor the shared rules decided."""
    if not path:
        return False  # native / VM frames: "(garbage collector)", "(program)", builtins
    if path.startswith(("node:", "internal/")) or "/node_modules/" in path:
        return False
    if platform == "python":
        # sentry-python marks project frames in_app=True and libraries False; it leaves the standard
        # library (and anything outside the project root) unset.
        return False
    if frame.get("module"):
        return not _PY_LIBRARY_RE.search(path)
    return True


def _looks_like_path(module: str) -> bool:
    # Node ESM frames use the file URL as `module` ("file:///srv/app/src/agent").
    return "://" in module or module.startswith("/") or "\\" in module


def _short_path(path: str) -> str:
    """Last two segments of a normalized path or URL ("src/agent.mjs"): readable and stable across hosts."""
    segments = [s for s in normalize_filename(path).split("/") if s]
    return "/".join(segments[-2:])


def _package(module: str, path: str) -> str:
    if module and not _looks_like_path(module):
        return module
    match = _NODE_MODULES_RE.search(path)
    if match:
        return match.group(1)
    if not path:
        return _short_path(module) if module else ""
    return _short_path(path)


def normalize_profile_frame(raw: dict, platform: str) -> dict:
    # Reuse the shared ingestion rules for `in_app` (node_modules, @sentry/*, CDN, extensions are never in-app).
    shared = normalize_frame(
        {
            "function": raw.get("function"),
            "module": raw.get("module"),
            "filename": raw.get("filename"),
            "abs_path": raw.get("abs_path"),
            "in_app": raw.get("in_app"),
        }
    )
    function = _text(raw.get("function") or raw.get("sym") or raw.get("instruction_addr"), 256) or "<desconocida>"
    module = _text(raw.get("module"), 256)
    filename = _slashes(_text(raw.get("filename"), 500))
    abs_path = _slashes(_text(raw.get("abs_path") or raw.get("file") or raw.get("path"), 500))
    path = abs_path or filename
    in_app = shared["in_app"]
    if in_app is None:
        in_app = _guess_in_app(platform, raw, path)
    elif in_app and path and _NODE_MODULES_RE.search(path):
        in_app = False
    package = _text(raw.get("package"), 256) if not module else ""
    package = _package(module, path) if not package else package
    return {
        "function": function,
        "module": module,
        "package": package[:256],
        "filename": filename or (abs_path.rsplit("/", 1)[-1] if abs_path else ""),
        "absPath": abs_path,
        "lineno": _int(raw.get("lineno")),
        "inApp": bool(in_app),
        "fingerprint": frame_fingerprint(function, package[:256]),
    }


# --- profile body --------------------------------------------------------------------------------


def _profile_body(payload: dict) -> tuple[list, list, list, dict]:
    body = payload.get("profile")
    if not isinstance(body, dict):
        raise InvalidProfile("Falta el objeto `profile`.")
    frames = body.get("frames")
    stacks = body.get("stacks")
    samples = body.get("samples")
    if not isinstance(frames, list) or not isinstance(stacks, list) or not isinstance(samples, list):
        raise InvalidProfile("`profile` debe tener `frames`, `stacks` y `samples`.")
    if len(frames) > conf.MAX_FRAMES or len(stacks) > conf.MAX_STACKS:
        raise InvalidProfile("El perfil tiene demasiados frames o stacks.")
    return frames, stacks, samples, _dict(body.get("thread_metadata"))


def _fill_body(
    profile: NormalizedProfile,
    frames: list,
    stacks: list,
    raw_samples: list[tuple[int, int, str]],
    thread_metadata: dict,
) -> None:
    """Normalize frames/stacks and the (offset_ns, stack index, thread id) samples into `profile`."""
    norm_frames = [normalize_profile_frame(f if isinstance(f, dict) else {}, profile.platform) for f in frames]
    # Deduplicate identical frames (same function, file, line) to keep blobs small.
    frame_map: list[int] = []
    unique: dict[tuple, int] = {}
    for frame in norm_frames:
        location = frame["absPath"] or frame["filename"]
        key = (frame["function"], frame["package"], location, frame["lineno"], frame["inApp"])
        index = unique.get(key)
        if index is None:
            index = unique[key] = len(profile.frames)
            profile.frames.append(frame)
        frame_map.append(index)

    stack_map: dict[int, int] = {}  # raw stack index -> normalized index (or -1 if invalid)
    norm_stacks: dict[tuple, int] = {}

    def stack_index(raw_index: int) -> int:
        cached = stack_map.get(raw_index)
        if cached is not None:
            return cached
        result = -1
        raw = stacks[raw_index] if 0 <= raw_index < len(stacks) else None
        if isinstance(raw, list):
            ids = []
            for frame_index in raw:
                if isinstance(frame_index, bool) or not isinstance(frame_index, int):
                    ids = None
                    break
                if not 0 <= frame_index < len(frame_map):
                    ids = None
                    break
                ids.append(frame_map[frame_index])
            if ids is not None:
                # Leaf-first on the wire; keep the leaf-most frames when too deep, store root -> leaf.
                ids = ids[: conf.MAX_STACK_DEPTH]
                ids.reverse()
                key = tuple(ids)
                result = norm_stacks.get(key, -1)
                if result < 0:
                    result = norm_stacks[key] = len(profile.stacks)
                    profile.stacks.append(ids)
        stack_map[raw_index] = result
        return result

    thread_index: dict[str, int] = {}
    max_samples = conf.max_samples()
    rows: list[tuple[int, int, int]] = []
    for offset, raw_stack, thread_id in raw_samples:
        if len(rows) >= max_samples:
            profile.truncated = True
            break
        index = stack_index(raw_stack)
        if index < 0:
            continue
        h = thread_index.get(thread_id)
        if h is None:
            if len(thread_index) >= conf.MAX_THREADS:
                profile.truncated = True
                continue
            h = thread_index[thread_id] = len(thread_index)
            meta = _dict(thread_metadata.get(thread_id))
            profile.threads.append({"id": thread_id, "name": _text(meta.get("name"), 100)})
        rows.append((offset, index, h))
    if not rows:
        raise InvalidProfile("El perfil no tiene muestras válidas.")
    rows.sort(key=lambda r: (r[0], r[2]))
    profile.sample_t = [r[0] for r in rows]
    profile.sample_s = [r[1] for r in rows]
    profile.sample_h = [r[2] for r in rows]


def _common_metadata(profile: NormalizedProfile, payload: dict) -> None:
    profile.environment = _text(payload.get("environment"), 64) or "production"
    profile.release = _text(payload.get("release"), 200)
    sdk = _dict(payload.get("client_sdk")) or _dict(payload.get("sdk"))
    profile.sdk_name = _text(sdk.get("name"), 64)
    profile.sdk_version = _text(sdk.get("version"), 64)
    profile.runtime = _name_version(payload.get("runtime"))
    profile.os = _name_version(payload.get("os"))
    profile.device_arch = _text(_dict(payload.get("device")).get("architecture"), 64)


def _name_version(value) -> str:
    info = _dict(value)
    return _text(" ".join(filter(None, [_text(info.get("name"), 50), _text(info.get("version"), 40)])), 100)


def _platform(payload: dict, item_headers: dict | None) -> str:
    value = _text(payload.get("platform"), 32) or _text((item_headers or {}).get("platform"), 32)
    return value.lower() or "other"


def parse_transaction_profile(payload: dict, now: datetime, item_headers: dict | None = None) -> NormalizedProfile:
    """`profile` item: sample format v1 with transaction metadata."""
    version = _text(payload.get("version"), 8)
    if version and version != "1":
        raise InvalidProfile(f"Versión de perfil no soportada: {version}.")
    if not isinstance(payload.get("profile"), dict):
        raise InvalidProfile("Formato de perfil no soportado (se espera el formato de muestras v1).")
    frames, stacks, samples, thread_metadata = _profile_body(payload)
    profile_id = _hex_id(payload.get("event_id")) or _hex_id(payload.get("profile_id"))
    if not profile_id:
        raise InvalidProfile("Falta `event_id` en el perfil.")

    transactions = payload.get("transactions")
    if not isinstance(transactions, list) or not transactions:
        transactions = [payload.get("transaction")] if isinstance(payload.get("transaction"), dict) else []
    txn = _dict(transactions[0]) if transactions else {}

    profile = NormalizedProfile(
        kind="transaction",
        profile_id=profile_id,
        platform=_platform(payload, item_headers),
        timestamp=parse_timestamp(payload.get("timestamp"), now),
        duration_ns=0,
    )
    _common_metadata(profile, payload)
    profile.transaction_name = _text(txn.get("name") or payload.get("transaction_name"), 200)
    profile.transaction_id = _hex_id(txn.get("id"))
    profile.trace_id = _hex_id(txn.get("trace_id"))
    profile.active_thread_id = _text(txn.get("active_thread_id"), 64)
    profile.profiler_id = _hex_id(payload.get("profiler_id"))

    raw_samples = []
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        offset = _int(sample.get("elapsed_since_start_ns"))
        stack = _int(sample.get("stack_id"))
        if offset is None or stack is None or offset < 0:
            continue
        raw_samples.append((offset, stack, _text(sample.get("thread_id"), 64) or "0"))
    _fill_body(profile, frames, stacks, raw_samples, thread_metadata)

    start_ns = _int(txn.get("relative_start_ns")) or 0
    end_ns = _int(txn.get("relative_end_ns")) or 0
    profile.duration_ns = end_ns - start_ns if end_ns > start_ns else profile.sample_t[-1]
    return profile


def parse_profile_chunk(payload: dict, now: datetime, item_headers: dict | None = None) -> NormalizedProfile:
    """`profile_chunk` item: continuous profiling, sample format v2 (absolute sample timestamps)."""
    version = _text(payload.get("version"), 8)
    if version != "2":
        raise InvalidProfile(f"Versión de fragmento no soportada: {version or 'ninguna'}.")
    frames, stacks, samples, thread_metadata = _profile_body(payload)
    chunk_id = _hex_id(payload.get("chunk_id"))
    profiler_id = _hex_id(payload.get("profiler_id"))
    if not chunk_id or not profiler_id:
        raise InvalidProfile("Faltan `chunk_id` o `profiler_id` en el fragmento.")

    timed = []
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        ts = _float(sample.get("timestamp"))
        stack = _int(sample.get("stack_id"))
        if ts is None or stack is None or ts <= 0:
            continue
        timed.append((ts, stack, _text(sample.get("thread_id"), 64) or "0"))
    if not timed:
        raise InvalidProfile("El fragmento no tiene muestras válidas.")
    start = min(t[0] for t in timed)
    try:
        start_dt = datetime.fromtimestamp(start, tz=UTC)
    except (OverflowError, OSError, ValueError):
        raise InvalidProfile("Marca de tiempo inválida en el fragmento.") from None
    if start_dt > now + timedelta(minutes=5):
        start_dt = now
    raw_samples = [(int(round((ts - start) * 1e9)), stack, tid) for ts, stack, tid in timed]

    profile = NormalizedProfile(
        kind="chunk",
        profile_id=chunk_id,
        platform=_platform(payload, item_headers),
        timestamp=min(start_dt, now),
        duration_ns=0,
        profiler_id=profiler_id,
    )
    _common_metadata(profile, payload)
    _fill_body(profile, frames, stacks, raw_samples, thread_metadata)
    profile.duration_ns = profile.sample_t[-1]
    return profile
