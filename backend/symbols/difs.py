"""Debug information file (DIF) detection: kind, debug id, code id, architecture and features.

Pure Python: Breakpad text, ELF (via pyelftools), Mach-O (thin and fat), PE (CodeView RSDS), PDB, Portable PDB,
WASM, ProGuard mappings and source bundles. sentry-cli sends the debug id it computed; detection fills in the
rest (and the debug id for uploads that do not carry one).
"""

import io
import json
import re
import struct
import uuid
import zipfile
from dataclasses import dataclass, field


class DebugFileKind:
    BREAKPAD = "breakpad"
    ELF = "elf"
    MACHO = "macho"
    PE = "pe"
    PDB = "pdb"
    PORTABLE_PDB = "portablepdb"
    WASM = "wasm"
    PROGUARD = "proguard"
    SOURCE_BUNDLE = "sourcebundle"
    BCSYMBOLMAP = "bcsymbolmap"
    IL2CPP = "il2cpp"
    UNKNOWN = "unknown"


DIF_KIND_CHOICES = [
    ("breakpad", "Breakpad"),
    ("elf", "ELF"),
    ("macho", "Mach-O / dSYM"),
    ("pe", "PE"),
    ("pdb", "PDB"),
    ("portablepdb", "Portable PDB"),
    ("wasm", "WASM"),
    ("proguard", "ProGuard"),
    ("sourcebundle", "Source bundle"),
    ("bcsymbolmap", "BCSymbolMap"),
    ("il2cpp", "IL2CPP"),
    ("unknown", "Desconocido"),
]

ELF_MACHINES = {3: "x86", 62: "x86_64", 40: "arm", 183: "arm64", 8: "mips", 21: "ppc64", 243: "riscv64"}
ELF_MACHINE_NAMES = {
    "EM_X86_64": "x86_64",
    "EM_386": "x86",
    "EM_AARCH64": "arm64",
    "EM_ARM": "arm",
    "EM_RISCV": "riscv64",
}
MACHO_CPUS = {7: "x86", 0x01000007: "x86_64", 12: "arm", 0x0100000C: "arm64", 0x0200000C: "arm64_32"}
PE_MACHINES = {0x14C: "x86", 0x8664: "x86_64", 0x1C0: "arm", 0x1C4: "arm", 0xAA64: "arm64"}
_PROGUARD_LINE_RE = re.compile(r"^\S+ -> \S+:\s*$", re.MULTILINE)
_UUID_IN_NAME_RE = re.compile(r"([0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12})")


@dataclass
class DifInfo:
    kind: str = DebugFileKind.UNKNOWN
    debug_id: str = ""
    code_id: str = ""
    arch: str = ""
    object_name: str = ""
    features: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)


def debug_id_from_guid_le(raw: bytes, appendix: int = 0) -> str:
    """Debug id of PE/PDB/ELF identifiers stored as a little-endian GUID."""
    text = str(uuid.UUID(bytes_le=bytes(raw[:16]).ljust(16, b"\0")))
    return f"{text}-{appendix:x}" if appendix else text


def debug_id_from_breakpad(identifier: str) -> str:
    hexes = identifier.strip().lower()
    if len(hexes) < 32:
        return ""
    base = str(uuid.UUID(hexes[:32]))
    age = hexes[32:].lstrip("0")
    return f"{base}-{age}" if age else base


def detect_dif(data: bytes, name: str = "") -> DifInfo:
    head = data[:64]
    try:
        if head.startswith(b"MODULE "):
            return _breakpad(data)
        if head.startswith(b"\x7fELF"):
            return _elf(data)
        if head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"):
            return _macho(data)
        if head[:4] == b"\xca\xfe\xba\xbe" and struct.unpack(">I", head[4:8])[0] < 32:
            return _fat_macho(data)
        if head.startswith(b"MZ"):
            return _pe(data)
        if head.startswith(b"Microsoft C/C++ MSF 7.00"):
            return DifInfo(kind=DebugFileKind.PDB, object_name=name, features=["debug"])
        if head.startswith(b"BSJB"):
            return DifInfo(kind=DebugFileKind.PORTABLE_PDB, object_name=name, features=["debug"])
        if head.startswith(b"\0asm"):
            return DifInfo(kind=DebugFileKind.WASM, object_name=name)
        if head.startswith(b"SYSB") or head.startswith(b"PK\x03\x04"):
            return _source_bundle(data, name)
        if head.startswith(b"BCSymbolMap Version"):
            return DifInfo(kind=DebugFileKind.BCSYMBOLMAP, object_name=name, debug_id=_uuid_from_name(name))
        if "proguard" in name.lower() or _PROGUARD_LINE_RE.search(data[:65536].decode("utf-8", "replace")):
            return DifInfo(
                kind=DebugFileKind.PROGUARD,
                object_name="proguard-mapping",
                debug_id=_uuid_from_name(name),
                features=["mapping"],
            )
        if name.endswith(".json") and b"il2cpp" in data[:4096].lower():
            return DifInfo(kind=DebugFileKind.IL2CPP, object_name=name)
    except (struct.error, ValueError, IndexError, KeyError):
        pass
    return DifInfo(kind=DebugFileKind.UNKNOWN, object_name=name)


def _uuid_from_name(name: str) -> str:
    match = _UUID_IN_NAME_RE.search(name or "")
    return str(uuid.UUID(match.group(1))) if match else ""


def _breakpad(data: bytes) -> DifInfo:
    first, _, rest = data.partition(b"\n")
    parts = first.decode("utf-8", "replace").strip().split(" ", 4)
    if len(parts) < 5:
        raise ValueError("invalid MODULE record")
    _, os_name, arch, identifier, object_name = parts
    features = set()
    code_id = ""
    for line in rest.split(b"\n", 200000):
        if line.startswith(b"FUNC "):
            features |= {"symtab", "debug"}
        elif line.startswith(b"PUBLIC "):
            features.add("symtab")
        elif line.startswith(b"STACK "):
            features.add("unwind")
        elif line.startswith(b"INFO CODE_ID "):
            code_id = line.split(b" ")[2].decode("ascii", "replace").lower()
    return DifInfo(
        kind=DebugFileKind.BREAKPAD,
        debug_id=debug_id_from_breakpad(identifier),
        code_id=code_id,
        arch=arch,
        object_name=object_name.strip(),
        features=sorted(features),
        data={"os": os_name},
    )


def _elf(data: bytes) -> DifInfo:
    from elftools.elf.elffile import ELFFile

    elf = ELFFile(io.BytesIO(data))
    machine = elf.header["e_machine"]
    arch = ELF_MACHINES.get(machine, "") if isinstance(machine, int) else ELF_MACHINE_NAMES.get(machine, "")
    info = DifInfo(kind=DebugFileKind.ELF, arch=arch)
    build_id = elf_build_id(elf)
    if build_id:
        info.code_id = build_id.hex()
        info.debug_id = debug_id_from_guid_le(build_id[:16].ljust(16, b"\0"))
    features = set()
    if elf.get_section_by_name(".symtab") or elf.get_section_by_name(".dynsym"):
        features.add("symtab")
    if elf.get_section_by_name(".debug_info") or elf.get_section_by_name(".zdebug_info"):
        features.add("debug")
    if elf.get_section_by_name(".eh_frame") or elf.get_section_by_name(".debug_frame"):
        features.add("unwind")
    info.features = sorted(features)
    info.data = {"type": {"ET_EXEC": "exe", "ET_DYN": "lib", "ET_REL": "rel"}.get(elf.header["e_type"], "other")}
    return info


def elf_build_id(elf) -> bytes | None:
    for section in elf.iter_sections():
        if section.header["sh_type"] != "SHT_NOTE":
            continue
        for note in section.iter_notes():
            if note["n_type"] == "NT_GNU_BUILD_ID":
                desc = note["n_desc"]
                return bytes.fromhex(desc) if isinstance(desc, str) else bytes(desc)
    return None


# --- Mach-O -----------------------------------------------------------------------------------

LC_SEGMENT = 0x1
LC_SYMTAB = 0x2
LC_SEGMENT_64 = 0x19
LC_UUID = 0x1B


@dataclass
class MachOHeader:
    endian: str
    is64: bool
    cputype: int
    filetype: int
    ncmds: int
    header_size: int


def macho_header(data: bytes, offset: int = 0) -> MachOHeader:
    magic = data[offset : offset + 4]
    if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        endian = "<"
    elif magic in (b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"):
        endian = ">"
    else:
        raise ValueError("not a Mach-O file")
    is64 = magic in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
    cputype, _sub, filetype, ncmds, _size, _flags = struct.unpack_from(endian + "iiIIII", data, offset + 4)
    return MachOHeader(endian, is64, cputype, filetype, ncmds, 32 if is64 else 28)


def iter_load_commands(data: bytes, offset: int = 0):
    header = macho_header(data, offset)
    pos = offset + header.header_size
    for _ in range(header.ncmds):
        cmd, size = struct.unpack_from(header.endian + "II", data, pos)
        yield cmd, pos, size, header
        pos += max(size, 8)


def _macho(data: bytes, offset: int = 0) -> DifInfo:
    header = macho_header(data, offset)
    info = DifInfo(kind=DebugFileKind.MACHO, arch=MACHO_CPUS.get(header.cputype, str(header.cputype)))
    features = set()
    for cmd, pos, _size, hdr in iter_load_commands(data, offset):
        if cmd == LC_UUID:
            raw = data[pos + 8 : pos + 24]
            info.debug_id = str(uuid.UUID(bytes=bytes(raw)))
            info.code_id = raw.hex()
        elif cmd == LC_SYMTAB:
            nsyms = struct.unpack_from(hdr.endian + "I", data, pos + 12)[0]
            if nsyms:
                features.add("symtab")
        elif cmd in (LC_SEGMENT, LC_SEGMENT_64):
            segname = data[pos + 8 : pos + 24].rstrip(b"\0")
            if segname == b"__DWARF":
                features.add("debug")
            if segname == b"__TEXT":
                features.add("unwind")
    info.features = sorted(features)
    info.data = {"type": {1: "rel", 2: "exe", 6: "lib", 10: "dbg"}.get(header.filetype, "other")}
    return info


def fat_slices(data: bytes) -> list[tuple[int, int]]:
    nfat = struct.unpack_from(">I", data, 4)[0]
    out = []
    for i in range(nfat):
        _cpu, _sub, off, size, _align = struct.unpack_from(">iiIII", data, 8 + i * 20)
        out.append((off, size))
    return out


def _fat_macho(data: bytes) -> DifInfo:
    slices = fat_slices(data)
    infos = [_macho(data, off) for off, _ in slices]
    main = infos[0] if infos else DifInfo(kind=DebugFileKind.MACHO)
    main.data["slices"] = [{"debugId": i.debug_id, "arch": i.arch} for i in infos]
    return main


# --- PE ---------------------------------------------------------------------------------------


def _pe(data: bytes) -> DifInfo:
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off : pe_off + 4] != b"PE\0\0":
        raise ValueError("not a PE file")
    machine, nsections, timestamp, _symptr, _nsyms, opt_size, _chars = struct.unpack_from("<HHIIIHH", data, pe_off + 4)
    opt = pe_off + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    is64 = magic == 0x20B
    size_of_image = struct.unpack_from("<I", data, opt + 56)[0]
    dir_base = opt + (112 if is64 else 96)
    debug_rva, debug_size = struct.unpack_from("<II", data, dir_base + 6 * 8)
    sections = []
    sec_base = opt + opt_size
    for i in range(nsections):
        _name, vsize, vaddr, rawsize, rawptr = struct.unpack_from("<8sIIII", data, sec_base + i * 40)
        sections.append((vaddr, max(vsize, rawsize), rawptr))

    def rva_to_offset(rva: int) -> int | None:
        for vaddr, size, rawptr in sections:
            if vaddr <= rva < vaddr + size:
                return rva - vaddr + rawptr
        return None

    info = DifInfo(
        kind=DebugFileKind.PE, arch=PE_MACHINES.get(machine, ""), code_id=f"{timestamp:08X}{size_of_image:x}"
    )
    offset = rva_to_offset(debug_rva) if debug_rva else None
    if offset is not None:
        for i in range(debug_size // 28):
            entry = offset + i * 28
            _c, _t, _maj, _min, dtype, size, _rva, rawptr = struct.unpack_from("<IIHHIIII", data, entry)
            if dtype == 2 and data[rawptr : rawptr + 4] == b"RSDS":
                guid = data[rawptr + 4 : rawptr + 20]
                age = struct.unpack_from("<I", data, rawptr + 20)[0]
                info.debug_id = debug_id_from_guid_le(guid, age)
                info.data["pdbName"] = data[rawptr + 24 : rawptr + size].split(b"\0", 1)[0].decode("utf-8", "replace")
    info.features = ["unwind"] if is64 else []
    return info


def _source_bundle(data: bytes, name: str) -> DifInfo:
    raw = data[8:] if data.startswith(b"SYSB") else data
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        return DifInfo(kind=DebugFileKind.UNKNOWN, object_name=name)
    attributes = manifest.get("attributes") or {}
    return DifInfo(
        kind=DebugFileKind.SOURCE_BUNDLE,
        debug_id=str(attributes.get("debug_id") or manifest.get("debug_id") or ""),
        object_name=str(attributes.get("object_name") or name),
        arch=str(attributes.get("arch") or ""),
        features=["sources"],
    )
