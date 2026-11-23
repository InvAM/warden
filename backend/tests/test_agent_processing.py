"""warden-agent: configuration, parsers, level detection, redaction and the journald source (fake journalctl)."""

import json
import subprocess
import sys

import pytest

from .agent_support import AGENT_DIR, AGENT_PATH, KEY, config, fake_journalctl, journal_entry, pipeline, wa

# --- configuration ----------------------------------------------------------------------------------------


def test_example_config_is_valid():
    cfg = wa.load_config(str(AGENT_DIR / "warden-agent.example.toml"))
    project = cfg.projects[0]
    assert (project.name, project.project_id, project.url) == ("warden", 1, "https://warden.patternqa.com")
    assert project.push_url == "https://warden.patternqa.com/loki/api/v1/push"
    assert [s.type for s in project.sources] == ["file", "file", "journald"]
    assert project.sources[2].units == ["warden-web.service", "warden-worker.service"]
    assert project.labels == {"host": "qa-ec2", "env": "qa", "app": "warden"}
    assert cfg.spool_max_bytes == 100 * 1024 * 1024


def test_dsn_and_explicit_key(tmp_path):
    assert wa.parse_dsn("https://abc0123456789abc@warden.example.com/42", "x") == (
        "https://warden.example.com",
        "abc0123456789abc",
        42,
    )
    assert wa.parse_dsn("http://k0123456789abcdef@localhost:8000/sub/3", "x") == (
        "http://localhost:8000/sub",
        "k0123456789abcdef",
        3,
    )
    cfg = config(tmp_path, "https://w.example.com/loki/api/v1/push/", [{"type": "file", "paths": ["/var/log/x.log"]}])
    project = cfg.projects[0]
    assert project.url == "https://w.example.com"
    assert project.authorization() == "Basic " + __import__("base64").b64encode(f"7:{KEY}".encode()).decode()
    assert project.sources[0].name == "file-1"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"projects": []}, "al menos un [[projects]]"),
        ({"colour": 1}, "clave desconocida `colour`"),
        ({"labels": {"bad-name": "x"}}, "nombre de etiqueta inválido"),
        ({"poll_interval": 0}, "`poll_interval` debe ser mayor que 0"),
        ({"delivery": {"batch_max_lines": 50000}}, "no puede superar 20000"),
        ({"delivery": {"spool": "yes"}}, "`spool` debe ser true o false"),
        ({"source": {"type": "syslog"}}, "`type` debe ser file o journald"),
        ({"source": {"type": "file", "paths": ["relativo.log"]}}, "rutas deben ser absolutas"),
        ({"source": {"type": "file", "paths": ["/x.log"], "parser": "xml"}}, "`parser` debe ser uno de"),
        ({"source": {"type": "file", "paths": ["/x.log"], "redact": ["(sin cerrar"]}}, "expresión regular inválida"),
        ({"source": {"type": "journald"}}, "falta `units`"),
        ({"source": {"type": "file", "paths": ["/x.log"], "tipo": 1}}, "clave desconocida `tipo`"),
        ({"key": "no-es-hex"}, "no parece una clave pública"),
    ],
)
def test_config_errors_are_clear(change, message):
    source = change.pop("source", {"type": "file", "paths": ["/var/log/a.log"]})
    key = change.pop("key", KEY)
    data = {
        "url": "https://warden.example.com",
        "projects": [{"project_id": 1, "public_key": key, "sources": [source]}],
        **change,
    }
    with pytest.raises(wa.ConfigError, match=message.replace("[", r"\[").replace("]", r"\]")):
        wa.parse_config(data)


def test_too_many_labels_rejected():
    labels = {f"l{i}": "x" for i in range(15)}
    with pytest.raises(wa.ConfigError, match="más de 15 etiquetas"):
        wa.parse_config(
            {
                "url": "https://w.example.com",
                "labels": labels,
                "projects": [{"project_id": 1, "public_key": KEY, "sources": [{"type": "file", "paths": ["/a"]}]}],
            }
        )


def test_cli_version_and_config_error():
    out = subprocess.run([sys.executable, str(AGENT_PATH), "--version"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and out.stdout.strip() == f"warden-agent {wa.__version__}"
    bad = subprocess.run(
        [sys.executable, str(AGENT_PATH), "--config", "/no/existe.toml", "--check"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bad.returncode == 2 and "No existe el archivo de configuración" in bad.stderr


def test_agent_uses_only_the_standard_library():
    source = AGENT_PATH.read_text(encoding="utf-8")
    imported = set()
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("import "):
            imported.add(stripped.split()[1].split(".")[0])
        elif stripped.startswith("from ") and " import " in stripped:
            imported.add(stripped.split()[1].split(".")[0])
    imported.discard("__future__")
    assert imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)


# --- parsers and level detection --------------------------------------------------------------------------


def test_nginx_combined_parser():
    line = (
        '203.0.113.9 - - [28/Oct/2026:10:00:00 -0500] "POST /api/0/envelope/?sentry_key=abc HTTP/1.1" 502 157 '
        '"-" "sentry.python/2.42.0"'
    )
    meta, level = wa.parse_nginx_combined(line)
    assert meta == {"status": "502", "method": "POST", "path": "/api/0/envelope/", "bytes": "157"}
    assert level == "error"
    assert wa.parse_nginx_combined('1.2.3.4 - u [x] "GET / HTTP/1.1" 404 -')[1] == "warn"
    assert wa.parse_nginx_combined('1.2.3.4 - - [x] "GET /ok HTTP/2.0" 200 5 "-" "curl"')[1] == "info"
    assert wa.parse_nginx_combined("no es nginx") == ({}, None)


def test_nginx_error_json_logfmt_parsers():
    assert wa.parse_nginx_error("2026/10/28 10:00:00 [crit] 12#12: *3 connect() failed") == ({}, "fatal")
    assert wa.parse_nginx_error("2026/10/28 10:00:00 [warn] 12#12: x")[1] == "warn"
    trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    meta, level = wa.parse_json(json.dumps({"levelname": "WARNING", "msg": "x", "trace_id": trace}))
    assert (meta, level) == ({"trace_id": trace}, "warn")
    assert wa.parse_json("{no json") == ({}, None)
    assert wa.parse_json('["lista"]') == ({}, None)
    meta, level = wa.parse_logfmt(f'ts=1 level=error msg="boom total" trace_id={trace}')
    assert (meta, level) == ({"trace_id": trace}, "error")


@pytest.mark.parametrize(
    ("line", "level"),
    [
        ("2026-10-28 10:00:00 ERROR No se pudo", "error"),
        ("[2026-10-28 10:00:00 +0000] [12] [WARNING] Worker timeout", "warn"),
        ('{"level":"debug","msg":"x"}', "debug"),
        ("level=info msg=listo", "info"),
        ("2026/10/28 10:00:00 [error] 1#1: upstream", "error"),
        ("CRITICAL base de datos caída", "fatal"),
        ("todo bien, sin errores en minúscula", None),
        ("INFORMATION no es un nivel exacto", None),
    ],
)
def test_detect_level(line, level):
    assert wa.detect_level(line) == level


def test_processor_redacts_before_parsing_and_hides_agent_keys():
    source = wa.SourceConfig(
        name="app",
        type="file",
        parser="logfmt",
        redact=[(wa.re.compile(r"password=\S+"), "password=***")],
        max_line_bytes=300,
    )
    processor = wa.Processor(source, secrets=[KEY])
    line, meta = processor.process(f"level=warn user=ana password=hunter2 dsn=https://{KEY.upper()}@w/7")
    assert line == "level=warn user=ana password=*** dsn=https://[REDACTED]@w/7"
    assert meta == {"level": "warn"}
    long_line, meta = processor.process("é" * 400)
    assert len(long_line.encode()) <= 300 and meta["truncated"] == "true"


def test_processor_level_precedence():
    source = wa.SourceConfig(name="a", type="file", parser="nginx_combined")
    processor = wa.Processor(source, [])
    nginx = '1.2.3.4 - - [x] "GET /ERROR HTTP/1.1" 200 5'
    assert processor.process(nginx)[1]["level"] == "info"  # the parser beats the word in the path
    assert processor.process("x", level="error")[1]["level"] == "error"
    assert processor.process("sin nivel", weak_level="info")[1]["level"] == "info"
    plain = wa.Processor(wa.SourceConfig(name="b", type="file", detect_level=False), [])
    assert "level" not in plain.process("ERROR pero sin detección")[1]


# --- journald ---------------------------------------------------------------------------------------------


def journald_cfg(tmp_path, journalctl, **source):
    return config(
        tmp_path,
        "http://127.0.0.1:9",
        [
            {
                "type": "journald",
                "name": "systemd",
                "units": ["warden-web.service", "warden-worker.service"],
                "journalctl": journalctl,
                "from_beginning": True,
                **source,
            }
        ],
    )


def drain(source, limit: float = 10.0):
    import time

    records = []
    deadline = time.monotonic() + limit
    while not source.exhausted() and time.monotonic() < deadline:
        got, _ = source.poll(time.monotonic())
        records.extend(got)
        time.sleep(0.02)
    return records


def test_journald_source_maps_fields(tmp_path):
    entries = [
        journal_entry(1, "Booting worker with pid: 10"),
        journal_entry(2, "Traceback ... ERROR algo falló"),  # priority 6 (stdout): the line decides
        journal_entry(3, "explícito", priority=3, unit="warden-worker.service"),
        journal_entry(4, list("bytes ñ".encode())),  # non UTF-8-safe MESSAGE arrives as a byte array
        journal_entry(5, "Started warden-web.service", unit="init.scope", UNIT="warden-web.service", priority=5),
        journal_entry(6, "   "),
        journal_entry(7, "del propio agente", unit="warden-agent.service"),
        journal_entry(8, "otra unidad", unit="ssh.service"),
    ]
    journalctl, _, argv_log = fake_journalctl(tmp_path, entries)
    # Even when the agent's own unit is listed, its lines are never shipped (no feedback loop).
    units = ["warden-web.service", "warden-worker.service", "warden-agent.service"]
    pipe, _ = pipeline(journald_cfg(tmp_path, journalctl, units=units), once=True)
    source = pipe.sources[0]
    records = drain(source)
    shipped = [(dict(r.labels)["unit"], r.line, r.meta.get("level")) for r in records if r.line is not None]
    assert shipped == [
        ("warden-web.service", "Booting worker with pid: 10", "info"),
        ("warden-web.service", "Traceback ... ERROR algo falló", "error"),
        ("warden-worker.service", "explícito", "error"),
        ("warden-web.service", "bytes ñ", "info"),
        ("warden-web.service", "Started warden-web.service", "info"),
    ]
    assert records[0].ts_ns == 1_761_664_979_000_001_000
    assert dict(records[0].labels) == {
        "host": "test-host",
        "env": "qa",
        "source": "systemd",
        "unit": "warden-web.service",
    }
    assert records[-1].pos_val == {"cursor": "s=abc;i=7"}  # own and blank lines still move the cursor
    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    assert "--unit=warden-web.service" in argv and "--unit=warden-worker.service" in argv
    assert "--output=json" in argv and "--follow" not in argv


def test_journald_resumes_after_saved_cursor_and_first_run_starts_now(tmp_path):
    entries = [journal_entry(i, f"línea {i}") for i in range(1, 4)]
    journalctl, _, argv_log = fake_journalctl(tmp_path, entries)
    cfg = journald_cfg(tmp_path, journalctl, from_beginning=False)
    pipe, state = pipeline(cfg, once=True)
    assert state.journal("tienda/systemd")["since"] > 1_700_000_000  # first run: from now on
    drain(pipe.sources[0])
    first = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    assert any(a.startswith("--since=@") for a in first)
    state.apply({("journald", "tienda/systemd"): {"cursor": "s=abc;i=2"}})
    state.save()
    pipe2, _ = pipeline(cfg, once=True)
    records = drain(pipe2.sources[0])
    assert [r.line for r in records] == ["línea 3"]
    second = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[1])
    assert "--after-cursor=s=abc;i=2" in second and not any(a.startswith("--since") for a in second)


def test_journald_follow_mode_and_stop(tmp_path):
    journalctl, _, argv_log = fake_journalctl(tmp_path, [journal_entry(1, "uno")])
    pipe, _ = pipeline(journald_cfg(tmp_path, journalctl), once=False)
    source = pipe.sources[0]
    import time

    deadline = time.monotonic() + 10
    got = []
    while not got and time.monotonic() < deadline:
        got = [r.line for r in source.poll(time.monotonic())[0]]
        time.sleep(0.02)
    assert got == ["uno"]
    assert "--follow" in json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])
    source.stop()
    assert source.proc.poll() is not None


def test_journald_missing_binary_does_not_crash(tmp_path):
    pipe, _ = pipeline(journald_cfg(tmp_path, ["/no/existe/journalctl"]), once=True)
    assert drain(pipe.sources[0]) == []
    assert pipe.sources[0].exhausted()
