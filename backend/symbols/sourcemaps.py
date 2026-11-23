"""Pure-Python source map (v3) parser and lookups.

Supports regular maps and index maps (`sections` with embedded `map`s), `sourceRoot`, `sourcesContent` and `names`.
Mappings are decoded once into compact per-line `array`s (5 ints per segment) so large maps stay small in memory;
lookups are a binary search. Columns are UTF-16 code units, as in the spec and in browser stack traces.

`symbolic` (Sentry's Rust library) has no Windows wheels, so this module is the implementation on every platform.
"""

import base64
import bisect
import json
import re
from array import array
from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlsplit

_B64 = {c: i for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")}
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
_SOURCE_MAPPING_URL_RE = re.compile(r"[#@]\s*sourceMappingURL=\s*(\S+)\s*$")


class SourceMapError(ValueError):
    pass


@dataclass
class Token:
    dst_line: int  # 0-based
    dst_col: int  # 0-based, UTF-16 units
    src_id: int  # -1 = no source
    src_line: int
    src_col: int
    name_id: int  # -1 = no name


@dataclass
class OriginalLocation:
    source: str  # resolved source URL / path
    source_id: int
    line: int  # 1-based
    column: int  # 1-based
    name: str | None


def decode_mappings(mappings: str) -> tuple[list[array], list[array]]:
    """Decode a `mappings` string into per-line (columns, data) arrays.

    `data` holds 4 ints per segment: source index, source line, source column, name index (-1 when absent).
    Segments of every line are sorted by generated column.
    """
    cols_lines: list[array] = []
    data_lines: list[array] = []
    cols = array("l")
    data = array("l")
    b64 = _B64
    gen_col = src = src_line = src_col = name = 0
    fields: list[int] = []
    value = shift = 0
    unsorted = False
    last_col = -1

    def flush() -> None:
        nonlocal gen_col, src, src_line, src_col, name, last_col, unsorted
        n = len(fields)
        if n == 0:
            return
        gen_col += fields[0]
        if gen_col < last_col:
            unsorted = True
        last_col = gen_col
        cols.append(gen_col)
        if n >= 4:
            src += fields[1]
            src_line += fields[2]
            src_col += fields[3]
            if n >= 5:
                name += fields[4]
                data.extend((src, src_line, src_col, name))
            else:
                data.extend((src, src_line, src_col, -1))
        else:
            data.extend((-1, -1, -1, -1))
        fields.clear()

    for ch in mappings:
        if ch == ",":
            flush()
            continue
        if ch == ";":
            flush()
            if unsorted:
                cols, data = _sort_line(cols, data)
            cols_lines.append(cols)
            data_lines.append(data)
            cols = array("l")
            data = array("l")
            gen_col = 0
            last_col = -1
            unsorted = False
            continue
        digit = b64.get(ch)
        if digit is None:
            if ch in " \n\r\t":
                continue
            raise SourceMapError(f"invalid base64 character {ch!r} in mappings")
        value += (digit & 31) << shift
        if digit & 32:
            shift += 5
            continue
        fields.append(-(value >> 1) if value & 1 else value >> 1)
        value = shift = 0
    flush()
    if unsorted:
        cols, data = _sort_line(cols, data)
    cols_lines.append(cols)
    data_lines.append(data)
    return cols_lines, data_lines


def _sort_line(cols: array, data: array) -> tuple[array, array]:
    order = sorted(range(len(cols)), key=lambda i: cols[i])
    new_cols = array("l", (cols[i] for i in order))
    new_data = array("l")
    for i in order:
        new_data.extend(data[i * 4 : i * 4 + 4])
    return new_cols, new_data


def _utf16_to_index(line: str, col: int) -> int:
    if line.isascii():
        return col
    encoded = line.encode("utf-16-le")
    return len(encoded[: col * 2].decode("utf-16-le", errors="ignore"))


class SourceMap:
    def __init__(
        self,
        sources: list[str],
        sources_content: list[str | None],
        names: list[str],
        cols_lines: list[array],
        data_lines: list[array],
        file: str | None = None,
        source_root: str = "",
    ):
        self.sources = sources
        self.sources_content = sources_content
        self.names = names
        self.cols_lines = cols_lines
        self.data_lines = data_lines
        self.file = file
        self.source_root = source_root

    # --- parsing --------------------------------------------------------------------------------

    @classmethod
    def from_bytes(cls, raw: bytes | str) -> "SourceMap":
        text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else raw
        # Some servers prefix maps with an XSSI guard.
        if text.startswith(")]}'"):
            text = text.split("\n", 1)[1] if "\n" in text else ""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SourceMapError(f"invalid JSON: {exc}") from None
        return cls.from_json(data)

    @classmethod
    def from_json(cls, data: dict) -> "SourceMap":
        if not isinstance(data, dict):
            raise SourceMapError("source map must be a JSON object")
        if "sections" in data:
            return cls._from_index(data)
        if not isinstance(data.get("mappings"), str):
            raise SourceMapError("source map without mappings")
        root = data.get("sourceRoot") or ""
        sources = [s if isinstance(s, str) else "" for s in data.get("sources") or []]
        if root:
            sources = [_join_root(root, s) for s in sources]
        contents = data.get("sourcesContent") or []
        contents = [c if isinstance(c, str) else None for c in contents]
        contents += [None] * (len(sources) - len(contents))
        names = [n if isinstance(n, str) else "" for n in data.get("names") or []]
        cols_lines, data_lines = decode_mappings(data["mappings"])
        return cls(sources, contents, names, cols_lines, data_lines, data.get("file"), root)

    @classmethod
    def _from_index(cls, data: dict) -> "SourceMap":
        sources: list[str] = []
        contents: list[str | None] = []
        names: list[str] = []
        cols_lines: list[array] = []
        data_lines: list[array] = []
        for section in data.get("sections") or []:
            if not isinstance(section, dict) or not isinstance(section.get("map"), dict):
                raise SourceMapError("index map sections must embed a `map` (`url` sections are not supported)")
            offset = section.get("offset") or {}
            line_off = int(offset.get("line") or 0)
            col_off = int(offset.get("column") or 0)
            sub = cls.from_json(section["map"])
            src_base, name_base = len(sources), len(names)
            sources.extend(sub.sources)
            contents.extend(sub.sources_content)
            names.extend(sub.names)
            while len(cols_lines) < line_off + len(sub.cols_lines):
                cols_lines.append(array("l"))
                data_lines.append(array("l"))
            for i, (cols, seg) in enumerate(zip(sub.cols_lines, sub.data_lines, strict=True)):
                target = line_off + i
                extra = col_off if i == 0 else 0
                new_data = array("l")
                for j in range(len(cols)):
                    s, sl, sc, n = seg[j * 4 : j * 4 + 4]
                    new_data.extend((s + src_base if s >= 0 else -1, sl, sc, n + name_base if n >= 0 else -1))
                if i == 0:
                    # Later sections win on the shared line: drop earlier segments at or past the offset.
                    keep = bisect.bisect_left(cols_lines[target], col_off)
                    cols_lines[target] = cols_lines[target][:keep] + array("l", (c + extra for c in cols))
                    data_lines[target] = data_lines[target][: keep * 4] + new_data
                else:
                    cols_lines[target] = array("l", cols)
                    data_lines[target] = new_data
        return cls(sources, contents, names, cols_lines, data_lines, data.get("file"))

    # --- lookups --------------------------------------------------------------------------------

    @property
    def token_count(self) -> int:
        return sum(len(c) for c in self.cols_lines)

    def _token(self, line: int, idx: int) -> Token:
        d = self.data_lines[line]
        return Token(line, self.cols_lines[line][idx], d[idx * 4], d[idx * 4 + 1], d[idx * 4 + 2], d[idx * 4 + 3])

    def lookup_token(self, line: int, col: int) -> Token | None:
        """Greatest mapped token at or before (line, col) (0-based), searching previous lines if needed."""
        if line < 0:
            return None
        line = min(line, len(self.cols_lines) - 1)
        idx = bisect.bisect_right(self.cols_lines[line], col) - 1
        while line >= 0:
            data = self.data_lines[line]
            while idx >= 0:
                if data[idx * 4] >= 0:
                    return self._token(line, idx)
                idx -= 1
            line -= 1
            if line >= 0:
                idx = len(self.cols_lines[line]) - 1
        return None

    def lookup(self, line: int, col: int) -> OriginalLocation | None:
        """Original location for a 1-based line / 1-based column of the generated file."""
        token = self.lookup_token(line - 1, max(col - 1, 0))
        if token is None or token.src_id >= len(self.sources):
            return None
        return OriginalLocation(
            source=self.sources[token.src_id],
            source_id=token.src_id,
            line=token.src_line + 1,
            column=token.src_col + 1,
            name=self.names[token.name_id] if 0 <= token.name_id < len(self.names) else None,
        )

    def iter_tokens_backwards(self, line: int, col: int, limit: int = 20000):
        line = min(line, len(self.cols_lines) - 1)
        if line < 0:
            return
        idx = bisect.bisect_right(self.cols_lines[line], col) - 1
        seen = 0
        while line >= 0 and seen < limit:
            while idx >= 0 and seen < limit:
                yield self._token(line, idx)
                idx -= 1
                seen += 1
            line -= 1
            if line >= 0:
                idx = len(self.cols_lines[line]) - 1

    def original_function_name(
        self, line: int, col: int, minified_name: str | None, minified_lines: list[str] | None
    ) -> str | None:
        """Original name of the enclosing function (1-based line/col of the error location).

        Walks tokens backwards from the location until it finds a named token whose minified text is the
        minified function name (e.g. the `t` of `function t(){...}`), like Sentry's `get_original_function_name`.
        """
        if not minified_name or not minified_lines:
            return None
        ident = _function_identifier(minified_name)
        if not ident:
            return None
        fallback = None
        for token in self.iter_tokens_backwards(line - 1, max(col - 1, 0)):
            if token.name_id < 0 or token.dst_line >= len(minified_lines):
                continue
            text = minified_lines[token.dst_line]
            start = _utf16_to_index(text, token.dst_col)
            if not text.startswith(ident, start):
                continue
            end = start + len(ident)
            if end < len(text) and (text[end].isalnum() or text[end] in "_$"):
                continue
            # Prefer the declaration of the function (`function t(`, `t=function`, `t=(`, `t(){` in classes)
            # over other uses of the same minified identifier (e.g. a parameter that shadows it).
            if _is_declaration(text, start, end):
                return self.names[token.name_id] or None
            if fallback is None:
                fallback = self.names[token.name_id] or None
        return fallback

    def source_lines(self, source_id: int) -> list[str] | None:
        if 0 <= source_id < len(self.sources_content) and self.sources_content[source_id] is not None:
            return self.sources_content[source_id].splitlines()
        return None


_DECL_BEFORE_RE = re.compile(r"(?:\bfunction\s*\*?|\bclass)\s*$")
_METHOD_BEFORE_RE = re.compile(r"(?:[{};,]|\bstatic|\basync|\bget|\bset|\*)\s*$")


def _is_declaration(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 40) : start]
    after = text[end : end + 3].lstrip()
    if _DECL_BEFORE_RE.search(before):
        return True
    if after.startswith("=") and not after.startswith(("==", "=>")):
        return True
    if after.startswith(":"):
        return True
    return after.startswith("(") and bool(_METHOD_BEFORE_RE.search(before))


def _function_identifier(name: str) -> str | None:
    name = name.strip()
    for prefix in ("new ", "async ", "get ", "set ", "*"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    name = name.split(" [as ", 1)[0]
    last = name.rsplit(".", 1)[-1]
    if last in ("<anonymous>", "") or not _IDENT_RE.fullmatch(last):
        return None
    return last


def _join_root(root: str, source: str) -> str:
    if not source or re.match(r"^[a-z][a-z0-9+.-]*:", source, re.IGNORECASE) or source.startswith("/"):
        return source
    return root.rstrip("/") + "/" + source


# --- helpers for minified files ---------------------------------------------------------------


def find_source_mapping_url(source: str) -> str | None:
    """`//# sourceMappingURL=...` of a minified file (last occurrence, looking at the tail only)."""
    tail = source[-4096:] if len(source) > 4096 else source
    for line in reversed(tail.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        match = _SOURCE_MAPPING_URL_RE.search(stripped)
        if match and stripped.startswith(("//", "/*")):
            return match.group(1).rstrip("*/").strip()
        if not stripped.startswith("//"):
            break
    return None


def decode_data_url(url: str) -> bytes | None:
    """Payload of a `data:application/json;base64,...` URL (inline source maps)."""
    if not url.startswith("data:") or "," not in url:
        return None
    meta, payload = url[5:].split(",", 1)
    if ";base64" in meta:
        try:
            return base64.b64decode(payload + "=" * (-len(payload) % 4))
        except ValueError:
            return None
    return unquote(payload).encode("utf-8")


def resolve_url(base: str, relative: str) -> str:
    """Join a source map / source reference with the URL of the file that references it.

    Works with real URLs, `~/path` and `app:///path` style names used in release artifacts.
    """
    if re.match(r"^[a-z][a-z0-9+.-]*:", relative, re.IGNORECASE):
        return relative
    if base.startswith("~"):
        joined = urljoin("http://__tilde__" + base[1:], relative)
        return "~" + urlsplit(joined).path
    return urljoin(base, relative)
