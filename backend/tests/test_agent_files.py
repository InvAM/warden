"""warden-agent file source: tail -F, rotation, globs, multiline, long lines, resume from saved positions."""

import os
import sys
import time
from types import SimpleNamespace

import pytest

from .agent_support import config, pipeline, poll_all, texts, wa

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="renaming a file that another handle keeps open is POSIX-only"
)


def file_cfg(tmp_path, paths, **source):
    return config(tmp_path, "http://127.0.0.1:9", [{"type": "file", "name": "app", "paths": paths, **source}])


def write(path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def append(path, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="") as fh:
        fh.write(text)


def test_classify_rotation_actions():
    st = SimpleNamespace(st_dev=1, st_ino=10, st_size=100)
    assert wa.classify(1, 10, 50, None) == "missing"
    assert wa.classify(1, 10, 50, st) == "same"
    assert wa.classify(1, 10, 150, st) == "truncated"
    assert wa.classify(1, 11, 50, st) == "replaced"
    assert wa.classify(2, 10, 50, st) == "replaced"
    assert wa.classify(0, 0, 50, st) == "same"  # no inode support: only truncation is detectable


def test_starts_at_end_and_follows_appends(tmp_path):
    log = tmp_path / "app.log"
    write(log, "antigua\n")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    assert texts(poll_all(source, 1.0)) == []
    append(log, "uno\ndos\ntres sin fin")
    records = poll_all(source, 2.0)
    assert texts(records) == ["uno", "dos"]
    assert records[-1].pos_val["offset"] == len("antigua\nuno\ndos\n")
    assert records[0].meta["filename"] == str(log)
    assert dict(records[0].labels) == {"host": "test-host", "env": "qa", "source": "app"}
    append(log, " (completa)\n")
    assert texts(poll_all(source, 3.0)) == ["tres sin fin (completa)"]


def test_from_beginning_crlf_and_blank_lines(tmp_path):
    log = tmp_path / "app.log"
    log.write_bytes(b"uno\r\n\r\n   \ndos\n")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)], from_beginning=True))
    records = poll_all(pipe.sources[0], 1.0)
    assert texts(records) == ["uno", "dos"]
    assert records[-1].pos_val["offset"] == log.stat().st_size  # blank lines still move the position


def test_start_at_end_skips_half_written_line(tmp_path):
    log = tmp_path / "app.log"
    write(log, "completa\nmitad de lín")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    append(log, "ea\nnueva\n")
    assert texts(poll_all(source, 2.0)) == ["nueva"]


def test_copytruncate_rotation(tmp_path):
    log = tmp_path / "app.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    append(log, "linea uno antes de rotar\nlinea dos antes de rotar\n")
    assert len(texts(poll_all(source, 2.0))) == 2
    with open(log, "w", encoding="utf-8", newline="") as fh:  # logrotate copytruncate: same file, size 0
        fh.write("tras truncar\n")
    assert texts(poll_all(source, 3.0)) == ["tras truncar"]


def test_truncated_and_rewritten_past_offset_is_detected_by_fingerprint(tmp_path):
    log = tmp_path / "app.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    first = "".join(f"2026-10-28 10:00:{i:02d} INFO primera tanda {i}\n" for i in range(3))
    append(log, first)
    assert len(texts(poll_all(source, 2.0))) == 3
    second = "".join(f"2026-10-28 11:00:{i:02d} INFO segunda tanda {i}\n" for i in range(6))
    with open(log, "w", encoding="utf-8", newline="") as fh:  # truncated + refilled past our offset
        fh.write(second)
    assert texts(poll_all(source, 3.0)) == second.splitlines()


@posix_only
def test_rename_and_create_rotation(tmp_path):
    log = tmp_path / "access.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    append(log, "a1\n")
    assert texts(poll_all(source, 2.0)) == ["a1"]
    os.rename(log, tmp_path / "access.log.1")
    append(tmp_path / "access.log.1", "a2 (el proceso aún escribía en el archivo viejo)\n")
    write(log, "b1\n")
    append(log, "b2\n")
    assert texts(poll_all(source, 3.0, rounds=4)) == ["a2 (el proceso aún escribía en el archivo viejo)", "b1", "b2"]
    append(log, "b3\n")
    assert texts(poll_all(source, 4.0)) == ["b3"]


@posix_only
def test_rotation_waits_for_the_writer_before_switching(tmp_path):
    cfg = file_cfg(tmp_path, [str(tmp_path / "app.log")])
    cfg.rotate_wait = 5.0
    log = tmp_path / "app.log"
    write(log, "")
    pipe, _ = pipeline(cfg)
    source = pipe.sources[0]
    poll_all(source, 1.0)
    os.rename(log, tmp_path / "app.log.1")
    write(log, "nuevo\n")
    assert texts(poll_all(source, 2.0)) == []
    append(tmp_path / "app.log.1", "tardía\n")
    assert texts(poll_all(source, 3.0)) == ["tardía"]
    assert texts(poll_all(source, 9.0)) == ["nuevo"]


def test_deleted_file_is_dropped_and_recreated_file_read_from_start(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    log = folder / "app.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(folder / "*.log")]))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    append(log, "uno\n")
    assert texts(poll_all(source, 2.0)) == ["uno"]
    source.stop()  # release the handle (Windows cannot delete open files)
    for tailed in source.files.values():
        tailed.fh = None
    source.files.clear()
    log.unlink()
    poll_all(source, 3.0)
    assert source.files == {}
    write(log, "de nuevo\n")
    assert texts(poll_all(source, 4.0)) == ["de nuevo"]


def test_glob_picks_up_new_files_from_the_start_and_excludes_compressed(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    write((folder / "a.log"), "ya estaba\n")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(folder / "*.log*")]))
    source = pipe.sources[0]
    assert texts(poll_all(source, 1.0)) == []
    write((folder / "b.log"), "archivo nuevo\n")
    (folder / "a.log.2.gz").write_bytes(b"\x1f\x8b binario")
    records = poll_all(source, 2.0)
    assert texts(records) == ["archivo nuevo"]
    assert records[0].meta["filename"] == str(folder / "b.log")
    assert sorted(os.path.basename(p) for p in source.files) == ["a.log", "b.log"]


def test_max_line_bytes_truncates_and_skips_the_rest(tmp_path):
    log = tmp_path / "app.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)], max_line_bytes=256))
    source = pipe.sources[0]
    poll_all(source, 1.0)
    append(log, "x" * 1000 + "\ncorta\n")
    records = [r for r in poll_all(source, 2.0) if r.line is not None]
    assert [len(r.line) for r in records] == [256, 5]
    assert records[0].meta["truncated"] == "true"
    assert "truncated" not in records[1].meta
    # Without newline yet: the first part is shipped now, the rest is skipped when it arrives.
    append(log, "y" * 600)
    assert [len(t) for t in texts(poll_all(source, 3.0))] == [256]
    append(log, "y" * 100 + "\nfin\n")
    assert texts(poll_all(source, 4.0)) == ["fin"]


PY_TRACEBACK = """2026-10-28 10:00:00 ERROR Falló el cobro
Traceback (most recent call last):
  File "/app/pagos.py", line 10, in cobrar
    raise ValueError("tarjeta")
ValueError: tarjeta

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/app/pagos.py", line 12, in cobrar
    raise RuntimeError("no se pudo")
RuntimeError: no se pudo
2026-10-28 10:00:01 INFO siguiente
"""


def test_multiline_python_tracebacks(tmp_path):
    log = tmp_path / "app.log"
    write(log, PY_TRACEBACK)
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)], from_beginning=True, multiline=True))
    source = pipe.sources[0]
    records = [r for r in poll_all(source, 1.0) if r.line is not None]
    assert len(records) == 1  # the last record waits for more lines (or the timeout)
    assert records[0].line == PY_TRACEBACK.split("\n2026-10-28 10:00:01")[0]
    assert records[0].meta["level"] == "error"
    # The position of a record is the end of its last line: the pending record is not confirmed yet.
    assert records[0].pos_val["offset"] == len(PY_TRACEBACK.split("2026-10-28 10:00:01")[0].encode())
    flushed = texts(poll_all(source, 1.0 + 5))
    assert flushed == ["2026-10-28 10:00:01 INFO siguiente"]


def test_multiline_start_regex_and_limits(tmp_path):
    log = tmp_path / "app.log"
    write(log, "[1] uno\nsigue\nsigue\n[2] dos\n" + "".join(f"l{i}\n" for i in range(5)) + "[3] tres\n")
    multiline = {"start": r"^\[\d+\]", "max_lines": 3, "timeout": 0.5}
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)], from_beginning=True, multiline=multiline))
    source = pipe.sources[0]
    got = texts(poll_all(source, 1.0)) + texts(poll_all(source, 2.0))
    assert got == ["[1] uno\nsigue\nsigue", "[2] dos\nl0\nl1", "l2\nl3\nl4", "[3] tres"]


def test_resume_from_saved_position_after_restart(tmp_path):
    log = tmp_path / "app.log"
    write(log, "uno\ndos\n")
    cfg = file_cfg(tmp_path, [str(log)], from_beginning=True)
    pipe, state = pipeline(cfg)
    records = poll_all(pipe.sources[0], 1.0)
    assert texts(records) == ["uno", "dos"]
    state.apply({records[0].pos_key: records[0].pos_val})  # only "uno" was confirmed by Warden
    state.save()
    pipe.sources[0].stop()
    append(log, "tres\n")
    pipe2, _ = pipeline(cfg)
    assert texts(poll_all(pipe2.sources[0], 1.0)) == ["dos", "tres"]
    pipe2.sources[0].stop()


def test_resume_detects_file_replaced_while_stopped(tmp_path):
    log = tmp_path / "app.log"
    write(log, "2026-10-28 contenido original de la primera versión del archivo de log\n")
    cfg = file_cfg(tmp_path, [str(log)], from_beginning=True)
    pipe, state = pipeline(cfg)
    records = poll_all(pipe.sources[0], 1.0)
    state.apply({records[-1].pos_key: records[-1].pos_val})
    state.save()
    pipe.sources[0].stop()
    log.unlink()
    write(log, "2026-10-29 otro archivo, recreado con el mismo nombre mientras el agente no corría\nB\n")
    pipe2, _ = pipeline(cfg)
    got = texts(poll_all(pipe2.sources[0], 1.0))
    pipe2.sources[0].stop()
    assert got == ["2026-10-29 otro archivo, recreado con el mismo nombre mientras el agente no corría", "B"]


@posix_only
def test_resume_finishes_file_rotated_while_stopped(tmp_path):
    log = tmp_path / "app.log"
    write(log, "uno\n")
    cfg = file_cfg(tmp_path, [str(log)], from_beginning=True)
    pipe, state = pipeline(cfg)
    records = poll_all(pipe.sources[0], 1.0)
    state.apply({records[-1].pos_key: records[-1].pos_val})
    state.save()
    pipe.sources[0].stop()
    append(log, "dos (escrita antes de rotar)\n")
    os.rename(log, tmp_path / "app.log.1")
    write(log, "tres\n")
    pipe2, _ = pipeline(cfg)
    assert texts(poll_all(pipe2.sources[0], 1.0, rounds=4)) == ["dos (escrita antes de rotar)", "tres"]


def test_unreadable_path_and_missing_files_do_not_crash(tmp_path, caplog):
    pipe, _ = pipeline(file_cfg(tmp_path, [str(tmp_path / "nada" / "*.log")]))
    assert poll_all(pipe.sources[0], 1.0) == []
    assert pipe.sources[0].exhausted()


def test_poll_is_cheap_when_idle(tmp_path):
    log = tmp_path / "app.log"
    write(log, "")
    pipe, _ = pipeline(file_cfg(tmp_path, [str(log)]))
    source = pipe.sources[0]
    start = time.perf_counter()
    for i in range(200):
        source.poll(1.0 + i)
    assert time.perf_counter() - start < 2.0
