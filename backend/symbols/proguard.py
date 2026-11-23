"""ProGuard / R8 `mapping.txt` parser and Java stack frame deobfuscation (pure Python).

Supports class and member mappings, line ranges (`start:end:` and `:origStart[:origEnd]`), inline frames (several
entries for the same obfuscated range, innermost first), R8 `sourceFile` metadata comments and outline
(`com.android.tools.r8.outline`) frames.
"""

import json
import re
from dataclasses import dataclass, field

_CLASS_RE = re.compile(r"^(?P<original>\S+) -> (?P<obfuscated>\S+):\s*(?:#.*)?$")
_MEMBER_RE = re.compile(
    r"^\s+(?:(?P<start>\d+):(?P<end>\d+):)?(?P<type>\S+)\s+(?:(?P<owner>[^\s(]+)\.)?(?P<name>[^\s.(]+)"
    r"\((?P<args>[^)]*)\)(?::(?P<ostart>\d+)(?::(?P<oend>\d+))?)?\s+->\s+(?P<obf>\S+)\s*$"
)


@dataclass
class MemberMapping:
    original_name: str
    original_class: str | None  # set when the method was inlined from another class
    start: int | None
    end: int | None
    original_start: int | None
    original_end: int | None
    arguments: str = ""
    return_type: str = ""

    def covers(self, line: int) -> bool:
        return self.start is not None and self.start <= line <= self.end

    def original_line(self, line: int | None) -> int | None:
        # `a:b:sig -> x` / `sig -> x`: line numbers were preserved.
        if self.original_start is None:
            return line
        # `a:b:sig:c -> x`: the whole range maps to line c (typical for inlined call sites).
        if line is None or self.start is None or self.original_end is None:
            return self.original_start
        # `a:b:sig:c:d -> x`: linear mapping.
        return self.original_start + (line - self.start)


@dataclass
class ClassMapping:
    original: str
    obfuscated: str
    source_file: str | None = None
    methods: dict[str, list[MemberMapping]] = field(default_factory=dict)


@dataclass
class JavaFrame:
    class_name: str
    method: str
    filename: str | None
    lineno: int | None


class ProguardMapper:
    def __init__(self, text: str):
        self.classes: dict[str, ClassMapping] = {}
        self.original_classes: dict[str, str] = {}
        current: ClassMapping | None = None
        for raw in text.splitlines():
            if not raw.strip():
                continue
            if raw.lstrip().startswith("#"):
                if current is not None and raw.startswith("#"):
                    self._metadata(current, raw)
                continue
            if not raw[0].isspace():
                match = _CLASS_RE.match(raw)
                current = None
                if match:
                    current = ClassMapping(match["original"], match["obfuscated"])
                    self.classes[current.obfuscated] = current
                    self.original_classes[current.original] = current.obfuscated
                continue
            if current is None:
                continue
            match = _MEMBER_RE.match(raw)
            if not match:
                continue  # fields
            member = MemberMapping(
                original_name=match["name"],
                original_class=match["owner"],
                start=int(match["start"]) if match["start"] else None,
                end=int(match["end"]) if match["end"] else None,
                original_start=int(match["ostart"]) if match["ostart"] else None,
                original_end=int(match["oend"]) if match["oend"] else None,
                arguments=match["args"],
                return_type=match["type"],
            )
            current.methods.setdefault(match["obf"], []).append(member)

    @staticmethod
    def _metadata(current: ClassMapping, raw: str) -> None:
        try:
            meta = json.loads(raw.lstrip("# ").strip())
        except ValueError:
            return
        if isinstance(meta, dict) and meta.get("id") == "sourceFile" and meta.get("fileName"):
            current.source_file = str(meta["fileName"])

    @property
    def class_count(self) -> int:
        return len(self.classes)

    def remap_class(self, obfuscated: str) -> str | None:
        mapping = self.classes.get(obfuscated)
        return mapping.original if mapping else None

    def _source_file(self, class_name: str, fallback: str | None) -> str | None:
        obf = self.original_classes.get(class_name)
        mapping = self.classes.get(obf) if obf else None
        if mapping and mapping.source_file:
            return mapping.source_file
        if fallback and fallback not in ("SourceFile", "Unknown Source", "R8"):
            return fallback
        simple = class_name.rsplit(".", 1)[-1].split("$", 1)[0]
        return f"{simple}.java" if simple else None

    def remap_frame(
        self, class_name: str, method: str, line: int | None, filename: str | None = None
    ) -> list[JavaFrame]:
        """Deobfuscated frames for one obfuscated frame, innermost first (inlined calls expand to several)."""
        mapping = self.classes.get(class_name)
        if mapping is None:
            return []
        members = mapping.methods.get(method) or []
        selected: list[MemberMapping] = []
        if line is not None:
            selected = [m for m in members if m.covers(line)]
        if not selected:
            no_range = [m for m in members if m.start is None]
            candidates = no_range or members
            # Ambiguous overloads with different names cannot be resolved: keep the first one.
            selected = candidates[:1]
        frames = []
        for member in selected:
            owner = member.original_class or mapping.original
            frames.append(
                JavaFrame(
                    class_name=owner,
                    method=member.original_name,
                    filename=self._source_file(owner, filename if owner == mapping.original else None),
                    lineno=member.original_line(line),
                )
            )
        if not frames:
            frames.append(JavaFrame(mapping.original, method, self._source_file(mapping.original, filename), line))
        return frames
