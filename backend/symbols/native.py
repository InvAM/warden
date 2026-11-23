"""Native symbol tables in pure Python: Breakpad `.sym`, ELF (symtab + DWARF lines) and Mach-O (symtab + DWARF
lines, e.g. dSYM companions). PE/PDB are stored but not symbolicated (convert them to Breakpad with `dump_syms`).

Addresses handed to `SymbolTable.lookup` are *relative to the image load address*; each table knows the address
the object was linked at (`base`).
"""

import bisect
import io
import struct
from dataclasses import dataclass, field

from .difs import LC_SEGMENT_64, LC_SYMTAB, fat_slices, iter_load_commands, macho_header


@dataclass
class SymbolInfo:
    function: str | None
    symbol_addr: int | None  # relative to the image
    filename: str | None = None
    lineno: int | None = None


@dataclass
class _LineTable:
    addrs: list[int] = field(default_factory=list)
    rows: list[tuple[str | None, int, bool]] = field(default_factory=list)  # (file, line, end_sequence)

    def lookup(self, addr: int) -> tuple[str | None, int] | None:
        i = bisect.bisect_right(self.addrs, addr) - 1
        if i < 0:
            return None
        filename, line, end = self.rows[i]
        if end:
            return None
        # Line 0 = compiler generated code: report the closest previous real line of the same sequence.
        j = i
        while line == 0 and j > 0 and not self.rows[j - 1][2]:
            j -= 1
            filename, line, _ = self.rows[j]
        return (filename, line) if line else (filename, 0)


class SymbolTable:
    kind = "unknown"

    def __init__(self):
        self.base = 0  # address the object was linked at (added to image-relative addresses)
        self._func_addrs: list[int] = []
        self._funcs: list[tuple[int, int, str]] = []  # (addr, size, name), absolute (linked) addresses
        self._lines: _LineTable | None = None

    # -- building --
    def _set_functions(self, funcs: list[tuple[int, int, str]]) -> None:
        funcs = sorted(set(funcs))
        # Fill missing sizes with the distance to the next symbol.
        out = []
        for i, (addr, size, name) in enumerate(funcs):
            if not size:
                nxt = next((a for a, _, _ in funcs[i + 1 :] if a > addr), None)
                size = (nxt - addr) if nxt else 0x1000
            out.append((addr, size, name))
        self._funcs = out
        self._func_addrs = [f[0] for f in out]

    def _set_lines(self, rows: list[tuple[int, str | None, int, bool]]) -> None:
        rows.sort(key=lambda r: (r[0], r[3]))  # end_sequence rows after real rows at the same address
        table = _LineTable()
        for addr, filename, line, end in rows:
            if table.addrs and table.addrs[-1] == addr:
                table.rows[-1] = (filename, line, end) if not end else table.rows[-1]
                continue
            table.addrs.append(addr)
            table.rows.append((filename, line, end))
        self._lines = table

    # -- lookups --
    def function_at(self, addr: int) -> tuple[int, str] | None:
        i = bisect.bisect_right(self._func_addrs, addr) - 1
        if i < 0:
            return None
        start, size, name = self._funcs[i]
        if addr < start + size:
            return start, name
        return None

    def line_at(self, addr: int) -> tuple[str | None, int] | None:
        return self._lines.lookup(addr) if self._lines else None

    def lookup(self, rel_addr: int) -> SymbolInfo | None:
        addr = rel_addr + self.base
        func = self.function_at(addr)
        line = self.line_at(addr)
        if func is None and line is None:
            return None
        return SymbolInfo(
            function=func[1] if func else None,
            symbol_addr=(func[0] - self.base) if func else None,
            filename=line[0] if line else None,
            lineno=(line[1] or None) if line else None,
        )

    @property
    def function_count(self) -> int:
        return len(self._funcs)


# --- Breakpad ---------------------------------------------------------------------------------


class BreakpadTable(SymbolTable):
    kind = "breakpad"

    def __init__(self, data: bytes):
        super().__init__()
        files: dict[int, str] = {}
        funcs: list[tuple[int, int, str]] = []
        rows: list[tuple[int, str | None, int, bool]] = []
        pending: list[tuple[int, int, int, int]] = []  # line records (addr, size, line, file) before FILE records
        for raw in data.split(b"\n"):
            line = raw.rstrip(b"\r").decode("utf-8", "replace")
            if not line:
                continue
            head = line.split(" ", 1)[0]
            if head == "FILE":
                _, num, name = line.split(" ", 2)
                files[int(num)] = name
            elif head == "FUNC":
                parts = line.split(" ")
                if parts[1] == "m":  # multiple symbols folded together
                    parts = parts[:1] + parts[2:]
                addr, size = int(parts[1], 16), int(parts[2], 16)
                funcs.append((addr, size, " ".join(parts[4:]) or None))
            elif head == "PUBLIC":
                parts = line.split(" ")
                if parts[1] == "m":
                    parts = parts[:1] + parts[2:]
                funcs.append((int(parts[1], 16), 0, " ".join(parts[3:]) or None))
            elif head in ("MODULE", "INFO", "STACK", "INLINE", "INLINE_ORIGIN"):
                continue
            elif head and all(c in "0123456789abcdefABCDEF" for c in head):
                parts = line.split(" ")
                if len(parts) >= 4:
                    pending.append((int(parts[0], 16), int(parts[1], 16), int(parts[2]), int(parts[3])))
        for addr, size, lineno, file_num in pending:
            rows.append((addr, files.get(file_num), lineno, False))
            rows.append((addr + size, None, 0, True))
        self._set_functions([f for f in funcs if f[2]])
        if rows:
            self._set_lines(rows)


# --- DWARF (shared by ELF and Mach-O) ---------------------------------------------------------


def _dwarf_line_rows(dwarf) -> list[tuple[int, str | None, int, bool]]:
    rows: list[tuple[int, str | None, int, bool]] = []
    for cu in dwarf.iter_CUs():
        try:
            program = dwarf.line_program_for_CU(cu)
        except Exception:  # noqa: BLE001 — malformed CUs are skipped
            continue
        if program is None:
            continue
        version = program.header.get("version", 4)
        file_entries = program.header.get("file_entry") or []
        dirs = program.header.get("include_directory") or []

        def file_name(index: int, entries=file_entries, dirs=dirs, version=version) -> str | None:
            i = index if version >= 5 else index - 1
            if not 0 <= i < len(entries):
                return None
            entry = entries[i]
            name = entry.name.decode("utf-8", "replace") if isinstance(entry.name, bytes) else str(entry.name)
            d = entry.dir_index if version >= 5 else entry.dir_index - 1
            if not name.startswith("/") and 0 <= d < len(dirs):
                directory = dirs[d].decode("utf-8", "replace") if isinstance(dirs[d], bytes) else str(dirs[d])
                if directory:
                    name = directory.rstrip("/") + "/" + name
            return name

        for entry in program.get_entries():
            state = entry.state
            if state is None:
                continue
            rows.append((state.address, file_name(state.file), state.line, bool(state.end_sequence)))
    return rows


# --- ELF --------------------------------------------------------------------------------------


class ElfTable(SymbolTable):
    kind = "elf"

    def __init__(self, data: bytes):
        from elftools.elf.elffile import ELFFile

        super().__init__()
        elf = ELFFile(io.BytesIO(data))
        loads = [s["p_vaddr"] for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]
        # Image-relative address 0 is the first loaded byte; ELF symbols use linked (virtual) addresses.
        self.base = (min(loads) & ~0xFFF) if loads else 0
        funcs: list[tuple[int, int, str]] = []
        for name in (".symtab", ".dynsym"):
            section = elf.get_section_by_name(name)
            if section is None or not hasattr(section, "iter_symbols"):
                continue
            for sym in section.iter_symbols():
                if sym["st_info"]["type"] in ("STT_FUNC", "STT_GNU_IFUNC") and sym["st_value"] and sym.name:
                    funcs.append((sym["st_value"], sym["st_size"], sym.name))
            if funcs:
                break
        self._set_functions(funcs)
        if elf.has_dwarf_info():
            try:
                rows = _dwarf_line_rows(elf.get_dwarf_info())
            except Exception:  # noqa: BLE001
                rows = []
            if rows:
                self._set_lines(rows)


# --- Mach-O -----------------------------------------------------------------------------------

_DWARF_SECTIONS = {
    "__debug_info": "debug_info_sec",
    "__debug_abbrev": "debug_abbrev_sec",
    "__debug_line": "debug_line_sec",
    "__debug_str": "debug_str_sec",
    "__debug_line_str": "debug_line_str_sec",
    "__debug_str_offs": "debug_str_offsets_sec",
    "__debug_addr": "debug_addr_sec",
    "__debug_ranges": "debug_ranges_sec",
    "__debug_rnglists": "debug_rnglists_sec",
    "__debug_aranges": "debug_aranges_sec",
    "__debug_loc": "debug_loc_sec",
    "__debug_loclists": "debug_loclists_sec",
}


class MachOTable(SymbolTable):
    kind = "macho"

    def __init__(self, data: bytes, debug_id: str | None = None):
        super().__init__()
        offset = 0
        if data[:4] == b"\xca\xfe\xba\xbe":
            offset = self._pick_slice(data, debug_id)
        header = macho_header(data, offset)
        e = header.endian
        funcs: list[tuple[int, int, str]] = []
        dwarf_sections: dict[str, tuple[int, int, int]] = {}
        text_vmaddr = None
        for cmd, pos, _size, _hdr in iter_load_commands(data, offset):
            if cmd == LC_SEGMENT_64:
                segname = data[pos + 8 : pos + 24].rstrip(b"\0").decode()
                vmaddr = struct.unpack_from(e + "Q", data, pos + 24)[0]
                nsects = struct.unpack_from(e + "I", data, pos + 64)[0]
                if segname == "__TEXT":
                    text_vmaddr = vmaddr
                for i in range(nsects):
                    sp = pos + 72 + i * 80
                    sectname = data[sp : sp + 16].rstrip(b"\0").decode()
                    sect_seg = data[sp + 16 : sp + 32].rstrip(b"\0").decode()
                    addr, size = struct.unpack_from(e + "QQ", data, sp + 32)
                    sect_off = struct.unpack_from(e + "I", data, sp + 48)[0]
                    if sect_seg == "__DWARF" and sectname in _DWARF_SECTIONS:
                        dwarf_sections[sectname] = (offset + sect_off, size, addr)
            elif cmd == LC_SYMTAB:
                symoff, nsyms, stroff, strsize = struct.unpack_from(e + "IIII", data, pos + 8)
                funcs = self._symbols(data, offset, e, symoff, nsyms, stroff, strsize, header.is64)
        self.base = text_vmaddr or 0
        self._set_functions(funcs)
        if "__debug_info" in dwarf_sections and "__debug_line" in dwarf_sections:
            try:
                rows = _dwarf_line_rows(self._dwarf(data, dwarf_sections, e == "<", header.cputype))
            except Exception:  # noqa: BLE001
                rows = []
            if rows:
                self._set_lines(rows)

    @staticmethod
    def _pick_slice(data: bytes, debug_id: str | None) -> int:
        from .difs import _macho

        slices = fat_slices(data)
        for off, _size in slices:
            if debug_id and _macho(data, off).debug_id == debug_id[:36]:
                return off
        return slices[0][0] if slices else 0

    @staticmethod
    def _symbols(data, offset, e, symoff, nsyms, stroff, strsize, is64) -> list[tuple[int, int, str]]:
        funcs = []
        entry = 16 if is64 else 12
        fmt = e + ("IBBHQ" if is64 else "IBBHI")
        strtab = data[offset + stroff : offset + stroff + strsize]
        for i in range(nsyms):
            strx, ntype, nsect, _desc, value = struct.unpack_from(fmt, data, offset + symoff + i * entry)
            if ntype & 0xE0 or (ntype & 0x0E) != 0x0E or not nsect or not value and nsect != 1:
                continue
            end = strtab.find(b"\0", strx)
            name = strtab[strx:end].decode("utf-8", "replace")
            if name.startswith("_"):
                name = name[1:]
            if name and not name.startswith(("ltmp", "l_")):
                funcs.append((value, 0, name))
        return funcs

    @staticmethod
    def _dwarf(data: bytes, sections: dict, little_endian: bool, cputype: int):
        from elftools.dwarf.dwarfinfo import DebugSectionDescriptor, DwarfConfig, DWARFInfo

        kwargs = {
            name: None
            for name in (
                "debug_info_sec",
                "debug_aranges_sec",
                "debug_abbrev_sec",
                "debug_frame_sec",
                "eh_frame_sec",
                "debug_str_sec",
                "debug_loc_sec",
                "debug_ranges_sec",
                "debug_line_sec",
                "debug_pubtypes_sec",
                "debug_pubnames_sec",
                "debug_addr_sec",
                "debug_str_offsets_sec",
                "debug_line_str_sec",
                "debug_loclists_sec",
                "debug_rnglists_sec",
                "debug_sup_sec",
                "gnu_debugaltlink_sec",
                "debug_types_sec",
            )
        }
        for sectname, (off, size, addr) in sections.items():
            stream = io.BytesIO(data[off : off + size])
            kwargs[_DWARF_SECTIONS[sectname]] = DebugSectionDescriptor(stream, sectname, off, size, addr)
        arch = "AArch64" if cputype == 0x0100000C else "x64"
        config = DwarfConfig(little_endian=little_endian, machine_arch=arch, default_address_size=8)
        return DWARFInfo(config=config, **kwargs)


def build_table(kind: str, data: bytes, debug_id: str | None = None) -> SymbolTable | None:
    if kind == "breakpad":
        return BreakpadTable(data)
    if kind == "elf":
        return ElfTable(data)
    if kind == "macho":
        return MachOTable(data, debug_id)
    return None
