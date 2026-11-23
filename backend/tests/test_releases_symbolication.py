"""ProGuard deobfuscation and native symbolication (Breakpad, ELF, Mach-O), unit and end to end."""

import uuid

import pytest

from issues.models import Event
from orgs.services import create_project
from symbols.difs import debug_id_from_breakpad, detect_dif
from symbols.native import build_table
from symbols.proguard import ProguardMapper
from symbols.services import create_debug_file

from .conftest import make_envelope
from .releases_support import fixture_bytes

PROGUARD_UUID = "4314f7d7-0022-5d29-a4d0-d315781fc999"
ELF_DEBUG_ID = "e5f296ae-dcec-edf5-a075-509f84935a86"


# --- ProGuard ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def mapper():
    return ProguardMapper(fixture_bytes("proguard/mapping.txt").decode())


def test_proguard_classes_and_source_files(mapper):
    assert mapper.class_count == 4
    assert mapper.remap_class("pe.pattern.shop.c") == "pe.pattern.shop.InvalidCartException"
    assert mapper.remap_class("unknown.Class") is None
    frame = mapper.remap_frame("pe.pattern.shop.a", "onCreate", 3)
    assert [(f.class_name, f.method, f.filename, f.lineno) for f in frame] == [
        ("pe.pattern.shop.CheckoutActivity", "onCreate", "CheckoutActivity.kt", 22)
    ]


def test_proguard_inline_frames_expand_innermost_first(mapper):
    frames = mapper.remap_frame("pe.pattern.shop.a", "b", 2)
    assert [(f.class_name, f.method, f.lineno) for f in frames] == [
        ("pe.pattern.shop.cart.CartTotals", "total", 18),
        ("pe.pattern.shop.CheckoutActivity", "onPayClicked", 31),
    ]
    assert frames[0].filename == "CartTotals.kt"


def test_proguard_line_ranges_and_unknown_methods(mapper):
    assert mapper.remap_frame("pe.pattern.shop.b.b", "a", 2)[0].lineno == 41
    assert mapper.remap_frame("pe.pattern.shop.a", "b", 3)[0].lineno == 33
    # Unknown method name in a known class keeps the method but deobfuscates the class.
    assert mapper.remap_frame("pe.pattern.shop.a", "zz", 1)[0].class_name == "pe.pattern.shop.CheckoutActivity"
    assert mapper.remap_frame("x.y", "a", 1) == []


@pytest.mark.usefixtures("warden_files")
def test_proguard_end_to_end(org, ingest):
    android = create_project(org, "Android", "android")
    create_debug_file(android, fixture_bytes("proguard/mapping.txt"), f"/proguard/{PROGUARD_UUID}.txt", PROGUARD_UUID)
    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "java",
        "exception": {
            "values": [
                {
                    "type": "c",
                    "module": "pe.pattern.shop",
                    "value": "Carrito inválido",
                    "stacktrace": {
                        "frames": [
                            {"module": "android.view.View", "function": "performClick", "lineno": 7, "in_app": False},
                            {
                                "module": "pe.pattern.shop.a",
                                "function": "b",
                                "lineno": 2,
                                "filename": "SourceFile",
                                "in_app": True,
                            },
                            {"module": "pe.pattern.shop.b.a", "function": "a", "lineno": 4, "in_app": True},
                        ]
                    },
                }
            ]
        },
        "debug_meta": {"images": [{"type": "proguard", "uuid": PROGUARD_UUID}]},
    }
    response = ingest(make_envelope([event]), key=android.keys.first().public_key, project_id=android.pk)
    assert response.status_code == 200
    stored = Event.objects.get(event_id=event["event_id"])
    exc = stored.data["exception"]["values"][0]
    assert (exc["module"], exc["type"]) == ("pe.pattern.shop", "InvalidCartException")
    frames = exc["stacktrace"]["frames"]
    assert [(f["module"], f["function"], f["lineno"]) for f in frames] == [
        ("android.view.View", "performClick", 7),
        ("pe.pattern.shop.CheckoutActivity", "onPayClicked", 31),
        ("pe.pattern.shop.cart.CartTotals", "total", 18),
        ("pe.pattern.shop.cart.CartTotals", "total", 18),
        ("pe.pattern.shop.cart.PriceRules", "discount", 40),
    ]
    assert frames[-1]["filename"] == "PriceRules.kt" and frames[-1]["data"]["deobfuscated_with"] == "proguard"
    assert len(exc["raw_stacktrace"]["frames"]) == 3
    assert stored.title == "InvalidCartException: Carrito inválido"
    assert stored.issue.culprit == "pe.pattern.shop.cart.PriceRules in discount"


@pytest.mark.usefixtures("warden_files")
def test_proguard_missing_mapping_is_reported(org, ingest):
    android = create_project(org, "Android", "android")
    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "java",
        "exception": {
            "values": [{"type": "c", "module": "a", "stacktrace": {"frames": [{"module": "a.b", "function": "c"}]}}]
        },
        "debug_meta": {"images": [{"type": "proguard", "uuid": PROGUARD_UUID}]},
    }
    ingest(make_envelope([event]), key=android.keys.first().public_key, project_id=android.pk)
    stored = Event.objects.get(event_id=event["event_id"])
    assert stored.data["processing_errors"] == [{"type": "proguard_missing_mapping", "mapping_uuid": PROGUARD_UUID}]


# --- debug file detection ---------------------------------------------------------------------


def test_detect_dif_kinds():
    elf = detect_dif(fixture_bytes("native/crash.elf"), "crash.elf")
    assert (elf.kind, elf.debug_id, elf.arch) == ("elf", ELF_DEBUG_ID, "x86_64")
    assert elf.code_id.startswith("ae96f2e5") and {"symtab", "debug", "unwind"} <= set(elf.features)
    macho = detect_dif(fixture_bytes("native/crash.macho"), "crash")
    assert (macho.kind, macho.arch) == ("macho", "arm64") and len(macho.debug_id) == 36
    sym = detect_dif(fixture_bytes("native/crash.sym"), "crash.sym")
    assert (sym.kind, sym.debug_id, sym.object_name) == ("breakpad", ELF_DEBUG_ID, "crash")
    assert detect_dif(fixture_bytes("proguard/mapping.txt"), f"proguard/{PROGUARD_UUID}.txt").debug_id == PROGUARD_UUID
    assert detect_dif(b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\0\0\0", "app.pdb").kind == "pdb"
    assert detect_dif(b"\x00garbage", "x").kind == "unknown"
    assert debug_id_from_breakpad("3249D99D0C4049318610F4E4FB0B69361") == "3249d99d-0c40-4931-8610-f4e4fb0b6936-1"


# --- native symbol tables ---------------------------------------------------------------------


def test_breakpad_table():
    table = build_table("breakpad", fixture_bytes("native/crash.sym"))
    info = table.lookup(0x16D0)
    assert (info.function, info.filename, info.lineno, info.symbol_addr) == (
        "trigger_crash",
        "/src/app/crash.c",
        13,
        0x16C0,
    )
    assert table.lookup(0x1575).function == "_start"
    assert table.lookup(0x9000) is None


def test_elf_table_with_dwarf_lines():
    table = build_table("elf", fixture_bytes("native/crash.elf"))
    assert table.base == 0x1000000
    assert (table.lookup(0x16D0).function, table.lookup(0x16D0).lineno) == ("trigger_crash", 13)
    assert (table.lookup(0x15CD).function, table.lookup(0x15CD).lineno) == ("compute_checksum", 7)
    assert table.lookup(0x172F).filename.endswith("crash.c")


def test_macho_tables():
    executable = build_table("macho", fixture_bytes("native/crash.macho"))
    assert executable.base == 0x100000000
    names = {executable.lookup(addr - executable.base).function for addr, _, _ in executable._funcs}
    assert {"compute_checksum", "trigger_crash", "main"} <= names
    # The relocatable object keeps its DWARF in the __DWARF segment (like a dSYM companion file).
    obj = build_table("macho", fixture_bytes("native/crash.macho.o"))
    info = obj.lookup(0x30)
    assert (info.function, info.filename, info.lineno) == ("compute_checksum", "crash.c", 7)


@pytest.mark.usefixtures("warden_files")
def test_native_event_end_to_end(org, ingest):
    native = create_project(org, "Native", "other")
    create_debug_file(native, fixture_bytes("native/crash.elf"), "crash.elf")
    base = 0x7F0000000000
    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "native",
        "level": "fatal",
        "exception": {
            "values": [
                {
                    "type": "SIGSEGV",
                    "value": "Segfault",
                    "stacktrace": {
                        "frames": [
                            {"instruction_addr": hex(base + 0x100010)},
                            {"instruction_addr": hex(base + 0x1734)},  # return address in main
                            {"instruction_addr": hex(base + 0x16D0)},  # crashing instruction
                        ]
                    },
                }
            ]
        },
        "debug_meta": {
            "images": [
                {
                    "type": "elf",
                    "code_file": "/opt/app/crash",
                    "debug_id": ELF_DEBUG_ID,
                    "image_addr": hex(base),
                    "image_size": 0x3000,
                },
                {
                    "type": "elf",
                    "code_file": "/usr/lib/libc.so.6",
                    "debug_id": "11111111-2222-3333-4444-555555555555",
                    "image_addr": hex(base + 0x100000),
                    "image_size": 0x1000,
                },
            ]
        },
    }
    response = ingest(make_envelope([event]), key=native.keys.first().public_key, project_id=native.pk)
    assert response.status_code == 200
    stored = Event.objects.get(event_id=event["event_id"])
    frames = stored.data["exception"]["values"][0]["stacktrace"]["frames"]
    libc, main, crash = frames
    assert (crash["function"], crash["lineno"], crash["filename"], crash["in_app"]) == (
        "trigger_crash",
        13,
        "crash.c",
        True,
    )
    assert crash["symbol_addr"] == hex(base + 0x16C0) and crash["package"] == "/opt/app/crash"
    assert (main["function"], main["lineno"]) == ("main", 17)
    # Unsymbolicated frames stay readable: image name + offset, not in-app.
    assert (libc["module"], libc["function"], libc["in_app"]) == ("libc.so.6", "0x10", False)
    assert libc["data"] == {"symbolicated": False, "image": "libc.so.6"}
    assert stored.data["processing_errors"] == [
        {
            "type": "native_missing_dsym",
            "image": "/usr/lib/libc.so.6",
            "debug_id": "11111111-2222-3333-4444-555555555555",
        }
    ]
    assert stored.issue.culprit == "crash.c in trigger_crash"
    raw = stored.data["exception"]["values"][0]["raw_stacktrace"]["frames"]
    assert raw[-1]["instruction_addr"] == hex(base + 0x16D0) and raw[-1].get("function") is None


@pytest.mark.usefixtures("warden_files")
def test_breakpad_preferred_and_broken_files_tolerated(org, ingest):
    native = create_project(org, "Native", "other")
    create_debug_file(native, fixture_bytes("native/crash.sym"), "crash.sym")
    base = 0x5000
    event = {
        "event_id": uuid.uuid4().hex,
        "platform": "native",
        "exception": {
            "values": [{"type": "EXC", "stacktrace": {"frames": [{"instruction_addr": hex(base + 0x16D0)}]}}]
        },
        "debug_meta": {
            "images": [{"type": "macho", "code_file": "crash", "debug_id": ELF_DEBUG_ID, "image_addr": hex(base)}]
        },
    }
    ingest(make_envelope([event]), key=native.keys.first().public_key, project_id=native.pk)
    frame = Event.objects.get(event_id=event["event_id"]).data["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert frame["function"] == "trigger_crash" and frame["data"]["symbolicated_with"] == "breakpad"
