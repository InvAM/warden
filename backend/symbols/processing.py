"""Ingest enricher: source maps (JavaScript), ProGuard (Java/Android) and native symbolication.

Runs before grouping (`ingest.hooks.register_event_enricher`), rewriting `event.data` frames in place. The original
frames are kept in `exception.values[].raw_stacktrace` (Sentry's name) and every rewritten frame gets
`data.symbolicated` plus where the mapping came from. Problems are recorded in `event.data["processing_errors"]`
and never fail ingestion.
"""

import copy
import logging
import posixpath
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from orgs.models import Project

from . import cache
from .models import ArtifactBundleEntry, DebugFile, ReleaseFile, StoredFile
from .native import build_table
from .proguard import ProguardMapper
from .services import normalize_debug_id, normalize_dif_id, read_file
from .sourcemaps import SourceMap, SourceMapError, decode_data_url, find_source_mapping_url, resolve_url

logger = logging.getLogger("warden.symbols")

JS_PLATFORMS = {"javascript", "node"}
JAVA_PLATFORMS = {"java", "android"}
NATIVE_IMAGE_TYPES = {"elf", "macho", "pe", "symbolic", "apple", "wasm"}
CONTEXT_LINES = 5
MAX_LINE_LENGTH = 1000
_JS_EXT_RE = re.compile(r"\.(?:m|c)?jsx?(?:[?#].*)?$")
_SYSTEM_LIB_RE = re.compile(r"^(/usr/lib/|/lib/|/lib64/|/System/Library/|/usr/lib64/|[A-Za-z]:\\Windows\\)", re.I)


# --- entry point ------------------------------------------------------------------------------


def enrich_event(ctx, event) -> None:
    project = getattr(ctx, "project", None)
    if project is None:
        return
    data = event.data
    processor = EventProcessor(project, data)
    processor.run()
    if processor.errors:
        data.setdefault("processing_errors", []).extend(processor.errors[:50])


def _stacktraces(data: dict):
    """(container, key) pairs holding stack traces: exception values and threads."""
    for exc in (data.get("exception") or {}).get("values") or []:
        if exc.get("stacktrace"):
            yield exc
    for thread in (data.get("threads") or {}).get("values") or []:
        if thread.get("stacktrace"):
            yield thread


def _keep_raw(container: dict) -> None:
    if "raw_stacktrace" not in container:
        container["raw_stacktrace"] = copy.deepcopy(container["stacktrace"])


class EventProcessor:
    def __init__(self, project: Project, data: dict):
        self.project = project
        self.data = data
        self.errors: list[dict] = []
        self.images = [i for i in (data.get("debug_meta") or {}).get("images") or [] if isinstance(i, dict)]

    def error(self, kind: str, **details) -> None:
        if not any(e.get("type") == kind and e.get("url") == details.get("url") for e in self.errors):
            self.errors.append({"type": kind, **details})

    def run(self) -> None:
        platform = self.data.get("platform") or ""
        if self._has_js_frames(platform):
            JavaScriptProcessor(self).process()
        if any(i.get("type") == "proguard" for i in self.images) and (
            platform in JAVA_PLATFORMS or self._has_module_frames()
        ):
            ProguardProcessor(self).process()
        if any((i.get("type") in NATIVE_IMAGE_TYPES and i.get("image_addr")) for i in self.images):
            NativeProcessor(self).process()

    def _frames(self):
        for container in _stacktraces(self.data):
            yield from container["stacktrace"]["frames"]

    def _has_js_frames(self, platform: str) -> bool:
        for frame in self._frames():
            if frame.get("platform") in JS_PLATFORMS or (
                platform in JS_PLATFORMS and frame.get("colno") and (frame.get("abs_path") or frame.get("filename"))
            ):
                return True
        return False

    def _has_module_frames(self) -> bool:
        return any(frame.get("module") for frame in self._frames())


# --- JavaScript: source maps ------------------------------------------------------------------


@dataclass
class Artifact:
    url: str
    file: StoredFile
    headers: dict
    origin: str  # "debug-id" | "release" | "bundle"
    debug_id: str = ""
    bundle_id: int | None = None


def url_candidates(abs_path: str) -> list[str]:
    """Names a release artifact may have for a frame URL (Sentry's `~/` convention included)."""
    clean = abs_path.split("#", 1)[0]
    no_query = clean.split("?", 1)[0]
    out = [clean, no_query]
    parts = urlsplit(no_query)
    if parts.scheme and parts.netloc:
        out.append("~" + (parts.path or "/"))
    elif parts.scheme in ("app", "file") or no_query.startswith("app:///"):
        out.append("~" + (parts.path or "/"))
    elif no_query.startswith("/"):
        out.append("~" + no_query)
    elif no_query.startswith("~"):
        out.append(no_query[1:])
    seen, unique = set(), []
    for candidate in out:
        if candidate and candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def display_filename(url: str) -> str:
    if url.startswith("webpack://"):
        rest = url[len("webpack://") :]
        # `webpack:///./src/x.js` -> `./src/x.js`; `webpack://ns/./src/x.js` -> `./src/x.js`
        rest = rest.split("/", 1)[1] if "/" in rest else rest
        return rest or url
    if url.startswith("~/"):
        return url[2:]
    parts = urlsplit(url)
    if parts.scheme in ("http", "https", "app", "file") and parts.path:
        return parts.path.lstrip("/")
    return url


def is_in_app_source(url: str) -> bool:
    lowered = url.lower()
    return not ("/node_modules/" in lowered or "webpack/bootstrap" in lowered or "/~/" in lowered)


class JavaScriptProcessor:
    def __init__(self, parent: EventProcessor):
        self.parent = parent
        self.project = parent.project
        self.release = parent.data.get("release") or ""
        self.dist = parent.data.get("dist") or ""
        self.debug_ids = {
            str(i.get("code_file")): normalize_debug_id(i.get("debug_id"))
            for i in parent.images
            if i.get("type") == "sourcemap" and i.get("code_file") and i.get("debug_id")
        }
        self._artifact_cache: dict = {}
        self._inline = False

    # artifact lookups ------------------------------------------------------------------------

    def _bundle_entries(self):
        return ArtifactBundleEntry.objects.filter(
            bundle__organization_id=self.project.organization_id, bundle__projects=self.project
        ).select_related("file", "bundle")

    def by_debug_id(self, debug_id: str, file_type: str) -> Artifact | None:
        key = ("debug", debug_id, file_type)
        if key not in self._artifact_cache:
            entry = (
                self._bundle_entries()
                .filter(debug_id=debug_id, file_type=file_type)
                .order_by("-bundle__date_uploaded", "-id")
                .first()
            )
            self._artifact_cache[key] = (
                Artifact(entry.url, entry.file, entry.headers, "debug-id", debug_id, entry.bundle_id) if entry else None
            )
        return self._artifact_cache[key]

    def by_url(self, url: str, prefer_bundle: int | None = None) -> Artifact | None:
        key = ("url", url, prefer_bundle)
        if key in self._artifact_cache:
            return self._artifact_cache[key]
        found = None
        candidates = url_candidates(url)
        if prefer_bundle is not None:
            entry = (
                ArtifactBundleEntry.objects.filter(bundle_id=prefer_bundle, url__in=candidates)
                .select_related("file")
                .first()
            )
            if entry:
                found = Artifact(entry.url, entry.file, entry.headers, "bundle", entry.debug_id, entry.bundle_id)
        if found is None and self.release:
            entries = {
                e.url: e
                for e in self._bundle_entries()
                .filter(bundle__release=self.release, bundle__dist=self.dist, url__in=candidates)
                .order_by("bundle__date_uploaded", "id")
            }
            files = {
                f.name: f
                for f in ReleaseFile.objects.filter(
                    organization_id=self.project.organization_id,
                    release=self.release,
                    dist=self.dist,
                    name__in=candidates,
                ).select_related("file")
            }
            for candidate in candidates:
                if candidate in entries:
                    e = entries[candidate]
                    found = Artifact(e.url, e.file, e.headers, "release", e.debug_id, e.bundle_id)
                    break
                if candidate in files:
                    f = files[candidate]
                    found = Artifact(f.name, f.file, f.headers, "release")
                    break
        self._artifact_cache[key] = found
        return found

    # loading ------------------------------------------------------------------------------------

    @staticmethod
    def source_text(stored: StoredFile) -> str:
        return cache.SOURCES.get_or_load(
            ("text", stored.checksum), lambda: read_file(stored).decode("utf-8", errors="replace")
        )

    @staticmethod
    def source_lines(stored: StoredFile) -> list[str]:
        return cache.SOURCES.get_or_load(
            ("lines", stored.checksum), lambda: JavaScriptProcessor.source_text(stored).splitlines()
        )

    @staticmethod
    def parse_map(cache_key, raw_loader) -> SourceMap | SourceMapError:
        def load():
            try:
                return SourceMap.from_bytes(raw_loader())
            except SourceMapError as exc:
                return exc
            except (ValueError, TypeError, KeyError) as exc:
                return SourceMapError(str(exc))

        return cache.SOURCE_MAPS.get_or_load(cache_key, load)

    def find_source_map(self, minified: Artifact | None, frame_url: str, debug_id: str | None):
        """Returns (SourceMap | SourceMapError | None, map_url)."""
        if debug_id:
            artifact = self.by_debug_id(debug_id, "source_map")
            if artifact:
                return self.parse_map(("file", artifact.file.checksum), lambda: read_file(artifact.file)), (
                    artifact.url or frame_url + ".map"
                )
        if minified is not None:
            base = minified.url or frame_url
            reference = None
            for name in ("sourcemap", "x-sourcemap"):
                for key, value in (minified.headers or {}).items():
                    if key.lower() == name and value:
                        reference = value
            if reference is None:
                reference = find_source_mapping_url(self.source_text(minified.file))
            if reference:
                inline = decode_data_url(reference)
                if inline is not None:
                    self._inline = True
                    return self.parse_map(("inline", minified.file.checksum), lambda: inline), base
                map_url = resolve_url(base, reference)
                artifact = self.by_url(map_url, prefer_bundle=minified.bundle_id)
                if artifact:
                    return self.parse_map(("file", artifact.file.checksum), lambda: read_file(artifact.file)), map_url
                return None, map_url
        artifact = self.by_url(frame_url.split("?", 1)[0] + ".map")
        if artifact:
            return self.parse_map(("file", artifact.file.checksum), lambda: read_file(artifact.file)), artifact.url
        return None, None

    def original_source_lines(self, sm: SourceMap, source_id: int, source_url: str, bundle_id) -> list[str] | None:
        lines = sm.source_lines(source_id)
        if lines is not None:
            return lines
        artifact = self.by_url(source_url, prefer_bundle=bundle_id)
        return self.source_lines(artifact.file) if artifact else None

    # processing ---------------------------------------------------------------------------------

    def process(self) -> None:
        for container in _stacktraces(self.parent.data):
            frames = container["stacktrace"]["frames"]
            original = copy.deepcopy(frames)
            changed = False
            for frame in frames:
                if self.process_frame(frame):
                    changed = True
            if changed and "raw_stacktrace" not in container:
                container["raw_stacktrace"] = {"frames": original}

    def process_frame(self, frame: dict) -> bool:
        abs_path = frame.get("abs_path") or frame.get("filename")
        lineno, colno = frame.get("lineno"), frame.get("colno")
        if not abs_path or not lineno or (frame.get("data") or {}).get("symbolicated"):
            return False
        if frame.get("platform") and frame["platform"] not in JS_PLATFORMS:
            return False
        if not colno:
            colno = 1  # some engines omit columns; map the start of the line
        debug_id = self.debug_ids.get(abs_path)
        minified = self.by_debug_id(debug_id, "minified_source") if debug_id else None
        if minified is None:
            minified = self.by_url(abs_path)
        self._inline = False
        sm, map_url = self.find_source_map(minified, abs_path, debug_id)
        if sm is None:
            if minified is None and (debug_id or self.release) and _JS_EXT_RE.search(abs_path):
                self.parent.error("js_no_source", url=abs_path)
            elif map_url:
                self.parent.error("js_missing_source_map", url=abs_path, sourcemap=map_url)
            return False
        if isinstance(sm, SourceMapError):
            self.parent.error("js_invalid_source_map", url=abs_path, sourcemap=map_url, detail=str(sm)[:200])
            return False
        location = sm.lookup(lineno, colno)
        if location is None:
            self.parent.error("js_invalid_source_mapping", url=abs_path, lineno=lineno, colno=colno)
            return False
        source_url = location.source
        if map_url and not re.match(r"^[a-z][a-z0-9+.-]*:", source_url, re.I) and not source_url.startswith("/"):
            source_url = resolve_url(map_url, source_url)
        minified_lines = self.source_lines(minified.file) if minified else None
        function = sm.original_function_name(lineno, colno, frame.get("function"), minified_lines)
        lines = self.original_source_lines(sm, location.source_id, source_url, minified.bundle_id if minified else None)
        frame.update(
            {
                "abs_path": source_url,
                "filename": display_filename(source_url),
                "lineno": location.line,
                "colno": location.column,
                "function": function or frame.get("function"),
                # Browser SDKs mark every URL frame in-app; the original source path tells the truth.
                "in_app": is_in_app_source(source_url),
            }
        )
        if lines:
            idx = location.line - 1
            if 0 <= idx < len(lines):
                frame["context_line"] = lines[idx][:MAX_LINE_LENGTH]
                frame["pre_context"] = [line[:MAX_LINE_LENGTH] for line in lines[max(0, idx - CONTEXT_LINES) : idx]]
                frame["post_context"] = [line[:MAX_LINE_LENGTH] for line in lines[idx + 1 : idx + 1 + CONTEXT_LINES]]
        else:
            frame["context_line"], frame["pre_context"], frame["post_context"] = None, [], []
        frame["data"] = {
            **(frame.get("data") or {}),
            "symbolicated": True,
            "sourcemap": "inline" if self._inline else map_url,
            "resolved_with": "debug-id" if debug_id and minified and minified.origin == "debug-id" else "release",
        }
        return True


# --- Java: ProGuard / R8 ----------------------------------------------------------------------


class ProguardProcessor:
    def __init__(self, parent: EventProcessor):
        self.parent = parent
        uuids = []
        for image in parent.images:
            if image.get("type") == "proguard":
                value = image.get("uuid") or image.get("debug_id")
                if value:
                    uuids.append(normalize_dif_id(str(value)))
        self.mappers: list[ProguardMapper] = []
        for uuid_value in dict.fromkeys(uuids):
            debug_file = (
                DebugFile.objects.filter(project=parent.project, debug_id=uuid_value, kind="proguard")
                .select_related("file")
                .first()
            )
            if debug_file is None:
                parent.error("proguard_missing_mapping", mapping_uuid=uuid_value)
                continue
            self.mappers.append(
                cache.PROGUARD.get_or_load(
                    debug_file.file.checksum,
                    lambda f=debug_file.file: ProguardMapper(read_file(f).decode("utf-8", errors="replace")),
                )
            )

    def remap_class(self, name: str) -> str | None:
        for mapper in self.mappers:
            original = mapper.remap_class(name)
            if original:
                return original
        return None

    def process(self) -> None:
        if not self.mappers:
            return
        for exc in (self.parent.data.get("exception") or {}).get("values") or []:
            exc_type, module = exc.get("type"), exc.get("module")
            if exc_type:
                full = f"{module}.{exc_type}" if module else exc_type
                original = self.remap_class(full)
                if original:
                    exc["module"], _, exc["type"] = original.rpartition(".")
                    exc["module"] = exc["module"] or None
        for container in _stacktraces(self.parent.data):
            frames = container["stacktrace"]["frames"]
            new_frames, changed = [], False
            for frame in frames:
                expanded = self.remap_frame(frame)
                if expanded is None:
                    new_frames.append(frame)
                else:
                    new_frames.extend(expanded)
                    changed = True
            if changed:
                _keep_raw(container)
                container["stacktrace"]["frames"] = new_frames

    def remap_frame(self, frame: dict) -> list[dict] | None:
        class_name, method = frame.get("module"), frame.get("function")
        if not class_name or not method or (frame.get("data") or {}).get("symbolicated"):
            return None
        for mapper in self.mappers:
            mapped = mapper.remap_frame(class_name, method, frame.get("lineno"), frame.get("filename"))
            if not mapped:
                continue
            out = []
            for java_frame in reversed(mapped):  # Sentry order: outermost (caller) first
                new = dict(frame)
                new.update(
                    {
                        "module": java_frame.class_name,
                        "function": java_frame.method,
                        "filename": java_frame.filename,
                        "abs_path": java_frame.filename,
                        "lineno": java_frame.lineno,
                        "data": {**(frame.get("data") or {}), "symbolicated": True, "deobfuscated_with": "proguard"},
                    }
                )
                out.append(new)
            return out
        return None


# --- native -----------------------------------------------------------------------------------


def _parse_addr(value) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        try:
            return int(text, 16) if text.startswith("0x") else int(text)
        except ValueError:
            return None
    return None


@dataclass
class NativeImage:
    code_file: str
    debug_id: str
    image_addr: int
    image_size: int | None
    image_vmaddr: int | None
    arch: str


class NativeProcessor:
    def __init__(self, parent: EventProcessor):
        self.parent = parent
        self.images: list[NativeImage] = []
        for image in parent.images:
            if image.get("type") not in NATIVE_IMAGE_TYPES:
                continue
            addr = _parse_addr(image.get("image_addr"))
            debug_id = image.get("debug_id") or image.get("uuid") or image.get("id")
            if addr is None or not debug_id:
                continue
            self.images.append(
                NativeImage(
                    code_file=str(image.get("code_file") or image.get("name") or ""),
                    debug_id=normalize_dif_id(str(debug_id)),
                    image_addr=addr,
                    image_size=_parse_addr(image.get("image_size")),
                    image_vmaddr=_parse_addr(image.get("image_vmaddr")),
                    arch=str(image.get("arch") or ""),
                )
            )
        self.images.sort(key=lambda i: i.image_addr)
        self._tables: dict[str, object] = {}

    def find_image(self, addr: int) -> NativeImage | None:
        found = None
        for image in self.images:
            if image.image_addr <= addr and (image.image_size is None or addr < image.image_addr + image.image_size):
                found = image
        return found

    def table_for(self, image: NativeImage):
        if image.debug_id in self._tables:
            return self._tables[image.debug_id]
        table = None
        candidates = DebugFile.objects.filter(
            project=self.parent.project, debug_id__in={image.debug_id, image.debug_id[:36]}
        ).select_related("file")
        # Prefer real debug info over plain symbol tables.
        order = {"breakpad": 0, "elf": 1, "macho": 1}
        for debug_file in sorted(candidates, key=lambda d: (order.get(d.kind, 9), "debug" not in d.features)):
            if debug_file.kind not in order:
                continue
            try:
                table = cache.SYMBOL_TABLES.get_or_load(
                    (debug_file.file.checksum, debug_file.debug_id),
                    lambda d=debug_file: build_table(d.kind, read_file(d.file), d.debug_id),
                )
            except Exception:  # noqa: BLE001 — a broken debug file must not fail ingestion
                logger.exception("cannot parse debug file %s", debug_file.pk)
                table = None
            if table is not None:
                break
        if table is None:
            self.parent.error("native_missing_dsym", image=image.code_file, debug_id=image.debug_id)
        self._tables[image.debug_id] = table
        return table

    def process(self) -> None:
        for container in _stacktraces(self.parent.data):
            frames = container["stacktrace"]["frames"]
            original = copy.deepcopy(frames)
            changed = False
            for index, frame in enumerate(frames):
                crashing = index == len(frames) - 1
                if self.process_frame(frame, crashing):
                    changed = True
            if changed and "raw_stacktrace" not in container:
                container["raw_stacktrace"] = {"frames": original}

    def process_frame(self, frame: dict, crashing: bool) -> bool:
        addr = _parse_addr(frame.get("instruction_addr"))
        if addr is None or (frame.get("data") or {}).get("symbolicated"):
            return False
        image = self.find_image(addr)
        if image is None:
            return False
        rel = addr - image.image_addr
        # Return addresses point after the call: look up the call instruction for caller frames.
        lookup = rel if crashing or frame.get("trust") == "context" else max(rel - 1, 0)
        package = image.code_file
        package_name = posixpath.basename(package.replace("\\", "/")) or package
        frame["package"] = package
        table = self.table_for(image)
        info = table.lookup(lookup) if table is not None else None
        data = dict(frame.get("data") or {})
        if info is None or not info.function:
            frame["module"] = frame.get("module") or package_name
            if not frame.get("function") or frame.get("function") in ("<unknown>", "?"):
                frame["function"] = f"0x{rel:x}"
            data.update({"symbolicated": False, "image": package_name})
            frame["data"] = data
            if frame.get("in_app") is None:
                frame["in_app"] = False
            return True
        frame["function"] = info.function
        if info.symbol_addr is not None:
            frame["symbol_addr"] = hex(image.image_addr + info.symbol_addr)
        if info.filename:
            frame["abs_path"] = info.filename
            frame["filename"] = posixpath.basename(info.filename.replace("\\", "/"))
        if info.lineno:
            frame["lineno"] = info.lineno
        if frame.get("in_app") is None:
            frame["in_app"] = not _SYSTEM_LIB_RE.match(package)
        data.update({"symbolicated": True, "symbolicated_with": table.kind, "image": package_name})
        frame["data"] = data
        return True
