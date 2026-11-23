#!/usr/bin/env python3
"""warden-agent: Warden's own agent for servers: logs and performance metrics.

Reads log files (tail -F semantics) and the systemd journal and ships them to Warden's Loki-compatible push endpoint
(`POST <warden>/loki/api/v1/push`, gzip JSON, `Authorization: Basic base64(<project id>:<public key>)`). It also
measures the server (CPU, memory, disks, network) and each project's resources (systemd units, nginx requests per
minute, folder sizes, PostgreSQL databases) and posts them to `POST <warden>/agent/v1/metrics` with the same key.

Single file, Python standard library only (Python >= 3.11), so it runs with the system `python3` without pip or a
virtualenv. Usage (see agent/README.md, in Spanish):

    python3 warden_agent.py --config /etc/warden-agent/config.toml            # run as a service
    python3 warden_agent.py --config /etc/warden-agent/config.toml --check    # validate config + auth, then exit
    python3 warden_agent.py --config /etc/warden-agent/config.toml --once     # ship what is there, then exit

Architecture (one pipeline per project):

    Source.poll()  ->  Record  ->  Sink.add()
      FileSource       (redact, parse, level)   LokiSink = Batcher (count / bytes / time) + Shipper thread
      JournaldSource                                       (gzip JSON push, retries, bounded memory queue + disk spool)
                                                                   |
    State  <-  CommitTracker  <-------- batch accepted, rejected for good, or spooled ---------------+

Sources only report *positions* (file inode + offset, journald cursor) inside records; positions are persisted only
after the batch that carries them was accepted by Warden (or written to the spool), in batch order. Delivery is
therefore at-least-once: after a crash the last unconfirmed lines are read again.

Metrics (see the "metrics" section): MetricsCollector thread + NginxStats -> MetricsSource -> MetricsSink (its own
Shipper: smaller memory queue and spool, oldest samples dropped first, so logs win under pressure).
"""

from __future__ import annotations

import argparse
import base64
import bisect
import collections
import datetime
import email.utils
import fnmatch
import glob
import gzip
import hashlib
import http.client
import itertools
import json
import logging
import os
import queue
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

__version__ = "1.1.0"

log = logging.getLogger("warden-agent")

USER_AGENT = f"warden-agent/{__version__}"
PUSH_PATH = "/loki/api/v1/push"
DEFAULT_CONFIG = "/etc/warden-agent/config.toml"
LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
MAX_LABELS = 15  # Warden's default WARDEN_LOG_MAX_LABELS
MAX_LABEL_VALUE = 512
SERVER_MAX_LINES = 20000  # Warden's WARDEN_LOG_MAX_LINES_PER_REQUEST
SERVER_MAX_BODY = 20 * 1024 * 1024
HEAD_BYTES = 64  # file fingerprint: first bytes, to tell a truncated / replaced file from the same one
READ_CHUNK = 256 * 1024  # bytes read per file and poll
JOURNAL_BATCH = 2000  # journald entries consumed per poll
MAX_FILES_PER_SOURCE = 512
DEFAULT_EXCLUDE = ("*.gz", "*.zip", "*.bz2", "*.xz", "*.zst", "*.lz4", "*.tmp")
SELF_UNIT = "warden-agent.service"
REDACTED = "[REDACTED]"
METRICS_PATH = "/agent/v1/metrics"
# Pseudo / virtual / image file systems that are not "disks" for the operator.
SKIP_FS = (
    "tmpfs",
    "devtmpfs",
    "overlay",
    "squashfs",
    "proc",
    "sysfs",
    "cgroup",
    "cgroup2",
    "devpts",
    "mqueue",
    "debugfs",
    "tracefs",
    "securityfs",
    "pstore",
    "bpf",
    "autofs",
    "hugetlbfs",
    "configfs",
    "fusectl",
    "ramfs",
    "nsfs",
    "efivarfs",
    "binfmt_misc",
    "rpc_pipefs",
    "nfsd",
    "selinuxfs",
    "fuse.lxcfs",
    "fuse.snapfuse",
    "fuse.portal",
    "iso9660",
    "udf",
)
NETWORK_FS = ("nfs", "nfs4", "cifs", "smb3", "fuse.sshfs", "glusterfs", "ceph", "efs")
MAX_MOUNTS = 32
MAX_DISKS = 32
MAX_IFACES = 16
MAX_UNITS = 64
MAX_NGINX_TIMES = 5000  # request times kept per minute for p50/p95 (reservoir sample)


# --- configuration ----------------------------------------------------------------------------------------


class ConfigError(Exception):
    """Invalid configuration; the message is in Spanish, for the operator."""


@dataclass
class MultilineConfig:
    start: re.Pattern | None = None  # None: indentation / Python traceback mode
    max_lines: int = 500
    timeout: float = 1.5


@dataclass
class SourceConfig:
    name: str
    type: str
    labels: dict[str, str] = field(default_factory=dict)
    parser: str | None = None
    detect_level: bool = True
    redact: list[tuple[re.Pattern, str]] = field(default_factory=list)
    max_line_bytes: int = 16384
    from_beginning: bool = False
    # file
    paths: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))
    multiline: MultilineConfig | None = None
    encoding: str = "utf-8"
    # journald
    units: list[str] = field(default_factory=list)
    journalctl: list[str] = field(default_factory=lambda: ["journalctl"])


@dataclass
class ProjectMetricsConfig:
    """`[projects.metrics]`: the project's resources on this server (all optional)."""

    enabled: bool = True
    units: list[str] = field(default_factory=list)  # systemd units (cgroup usage + state); patterns allowed
    nginx_vhost: str | None = None  # name of the request metrics computed from the nginx_combined sources
    paths: list[str] = field(default_factory=list)  # folders whose disk usage is measured
    databases: list[str] = field(default_factory=list)  # PostgreSQL databases ([metrics.postgres])


@dataclass
class MetricsConfig:
    """`[metrics]`: server performance metrics, sent to `POST <warden>/agent/v1/metrics`."""

    enabled: bool = True
    interval: float = 15.0
    host: bool = True  # CPU, memory, disks, network of the whole server
    host_project: str | None = None  # project that carries the server metrics (default: the first one)
    host_name: str | None = None  # default: the `host` label, else the machine's hostname
    root: str = "/"  # where /proc, /sys and /etc are read (tests use a fixture tree)
    exclude_fs: list[str] = field(default_factory=lambda: list(SKIP_FS))
    du_interval: float = 600.0
    du_max_entries: int = 200_000
    du_max_seconds: float = 5.0
    systemctl: list[str] = field(default_factory=lambda: ["systemctl"])
    postgres: bool = False
    psql: list[str] = field(default_factory=lambda: ["psql", "-h", "127.0.0.1", "-d", "postgres"])
    queue_max_bytes: int = 2 * 1024 * 1024
    spool: bool = True
    spool_max_bytes: int = 10 * 1024 * 1024


@dataclass
class ProjectConfig:
    name: str
    url: str
    project_id: int
    public_key: str
    labels: dict[str, str]
    sources: list[SourceConfig]
    metrics: ProjectMetricsConfig | None = None

    @property
    def push_url(self) -> str:
        return self.url + PUSH_PATH

    @property
    def metrics_url(self) -> str:
        return self.url + METRICS_PATH

    def authorization(self) -> str:
        token = base64.b64encode(f"{self.project_id}:{self.public_key}".encode()).decode("ascii")
        return f"Basic {token}"


@dataclass
class AgentConfig:
    projects: list[ProjectConfig]
    state_dir: str = "/var/lib/warden-agent"
    poll_interval: float = 0.5
    stats_interval: float = 300.0
    log_level: str = "info"
    batch_max_lines: int = 1000
    batch_max_bytes: int = 1024 * 1024
    batch_max_wait: float = 2.0
    timeout: float = 15.0
    backoff_base: float = 0.5
    backoff_max: float = 60.0
    queue_max_bytes: int = 16 * 1024 * 1024
    spool: bool = True
    spool_max_bytes: int = 100 * 1024 * 1024
    shutdown_timeout: float = 10.0
    once_max_attempts: int = 4
    rotate_wait: float = 2.0
    glob_interval: float = 2.0
    metrics: MetricsConfig = field(default_factory=MetricsConfig)
    labels: dict[str, str] = field(default_factory=dict)  # global `[labels]`
    path: str = ""


_KINDS = {
    str: "un texto",
    bool: "true o false",
    int: "un número entero",
    float: "un número",
    list: "una lista",
    dict: "una tabla",
}


class _Table:
    """Typed access to a TOML table that remembers which keys were read, to reject unknown (mistyped) keys."""

    def __init__(self, data, where: str):
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: se esperaba una tabla.")
        self.data, self.where, self.used = data, where, set()

    def get(self, key: str, kind, default=None, required: bool = False):
        self.used.add(key)
        if key not in self.data:
            if required:
                raise ConfigError(f"{self.where}: falta `{key}`.")
            return default
        value = self.data[key]
        ok = isinstance(value, kind) and not (kind in (int, float) and isinstance(value, bool))
        if kind is float and isinstance(value, int) and not isinstance(value, bool):
            value, ok = float(value), True
        if not ok:
            kinds = kind if isinstance(kind, tuple) else (kind,)
            expected = " o ".join(_KINDS.get(k, k.__name__) for k in kinds)
            raise ConfigError(f"{self.where}: `{key}` debe ser {expected}.")
        return value

    def positive(self, key: str, kind, default, minimum=0):
        value = self.get(key, kind, default)
        if value is None or value < minimum or (minimum == 0 and value <= 0):
            bound = "mayor que 0" if minimum == 0 else f"al menos {minimum}"
            raise ConfigError(f"{self.where}: `{key}` debe ser {bound}.")
        return value

    def done(self) -> None:
        unknown = sorted(set(self.data) - self.used)
        if unknown:
            raise ConfigError(f"{self.where}: clave desconocida `{unknown[0]}`.")


def _labels(value, where: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f'{where}: `labels` debe ser una tabla (labels = {{ app = "api" }}).')
    out = {}
    for name, label in value.items():
        if not LABEL_NAME_RE.match(name):
            raise ConfigError(f"{where}: nombre de etiqueta inválido `{name}` (letras, números y _).")
        if not isinstance(label, str | int | float) or isinstance(label, bool) or str(label) == "":
            raise ConfigError(f"{where}: la etiqueta `{name}` debe ser un texto no vacío.")
        if len(str(label)) > MAX_LABEL_VALUE:
            raise ConfigError(f"{where}: la etiqueta `{name}` supera {MAX_LABEL_VALUE} caracteres.")
        out[name] = str(label)
    return out


def _regex(pattern, where: str) -> re.Pattern:
    try:
        return re.compile(pattern)
    except (re.error, TypeError) as exc:
        raise ConfigError(f"{where}: expresión regular inválida {pattern!r}: {exc}") from None


def _redact_rules(value, where: str) -> list[tuple[re.Pattern, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where}: `redact` debe ser una lista de expresiones regulares.")
    rules = []
    for item in value:
        if isinstance(item, str):
            rules.append((_regex(item, where), REDACTED))
        elif isinstance(item, dict):
            table = _Table(item, f"{where} redact")
            pattern = table.get("pattern", str, required=True)
            replace = table.get("replace", str, REDACTED)
            table.done()
            rules.append((_regex(pattern, where), replace))
        else:
            raise ConfigError(f'{where}: cada regla de `redact` es un texto o {{ pattern = "…", replace = "…" }}.')
    return rules


def _str_list(value, where: str, key: str) -> list[str]:
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"{where}: `{key}` debe ser una lista de textos.")
    return list(value)


def parse_dsn(dsn: str, where: str) -> tuple[str, str, int]:
    """`https://<key>@host[/prefix]/<id>` -> (base url, public key, project id)."""
    parts = urllib.parse.urlsplit(dsn.strip())
    path, _, project = parts.path.rstrip("/").rpartition("/")
    if parts.scheme not in ("http", "https") or not parts.username or not parts.hostname or not project.isdecimal():
        raise ConfigError(f"{where}: DSN inválido (formato https://<clave>@<host>/<id>).")
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme}://{host}{path}", parts.username, int(project)


def _url(value: str, where: str) -> str:
    parts = urllib.parse.urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(f"{where}: `url` debe ser la URL de Warden, p. ej. https://warden.example.com.")
    url = value.strip().rstrip("/")
    if url.endswith(PUSH_PATH):
        url = url[: -len(PUSH_PATH)]
    return url


PARSER_NAMES = ("nginx_combined", "nginx_error", "json", "logfmt")


def _source(raw, where: str, index: int) -> SourceConfig:
    table = _Table(raw, where)
    kind = table.get("type", str, required=True)
    if kind not in SOURCE_TYPES:
        raise ConfigError(f"{where}: `type` debe ser {' o '.join(sorted(SOURCE_TYPES))} (es {kind!r}).")
    name = table.get("name", str, f"{kind}-{index + 1}")
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        raise ConfigError(f"{where}: `name` solo puede tener letras, números, _ . -")
    where = f"{where} ({name})"
    source = SourceConfig(name=name, type=kind)
    source.labels = _labels(table.get("labels", dict), where)
    source.parser = table.get("parser", str)
    if source.parser in ("", "none"):
        source.parser = None
    if source.parser is not None and source.parser not in PARSER_NAMES:
        raise ConfigError(f"{where}: `parser` debe ser uno de {', '.join(PARSER_NAMES)} o none.")
    source.detect_level = table.get("detect_level", bool, True)
    source.redact = _redact_rules(table.get("redact", list), where)
    source.max_line_bytes = table.positive("max_line_bytes", int, 16384, minimum=256)
    source.from_beginning = table.get("from_beginning", bool, False)
    if kind == "file":
        source.paths = _str_list(table.get("paths", (list, str), required=True), where, "paths")
        if not source.paths:
            raise ConfigError(f"{where}: `paths` no puede estar vacío.")
        for path in source.paths:
            if not (path.startswith("/") or os.path.isabs(path)):
                raise ConfigError(f"{where}: las rutas deben ser absolutas ({path}).")
        source.exclude = _str_list(table.get("exclude", list, list(DEFAULT_EXCLUDE)), where, "exclude")
        source.encoding = table.get("encoding", str, "utf-8")
        try:
            "".encode(source.encoding)
        except LookupError:
            raise ConfigError(f"{where}: codificación desconocida {source.encoding!r}.") from None
        multiline = table.get("multiline", (bool, dict))
        if multiline is True:
            source.multiline = MultilineConfig()
        elif isinstance(multiline, dict):
            mt = _Table(multiline, f"{where} multiline")
            start = mt.get("start", str)
            source.multiline = MultilineConfig(
                start=_regex(start, where) if start else None,
                max_lines=mt.positive("max_lines", int, 500, minimum=1),
                timeout=mt.positive("timeout", float, 1.5),
            )
            mt.done()
    else:
        source.units = _str_list(table.get("units", (list, str), required=True), where, "units")
        if not source.units:
            raise ConfigError(f"{where}: `units` no puede estar vacío.")
        source.journalctl = _str_list(table.get("journalctl", (list, str), ["journalctl"]), where, "journalctl")
    table.done()
    return source


def parse_config(data: dict, path: str = "") -> AgentConfig:
    top = _Table(data, "config")
    url = top.get("url", str)
    url = _url(url, "config") if url else None
    labels = _labels(top.get("labels", dict), "config")
    cfg = AgentConfig(projects=[], path=path, labels=labels)
    cfg.state_dir = top.get("state_dir", str, cfg.state_dir)
    cfg.poll_interval = top.positive("poll_interval", float, cfg.poll_interval)
    cfg.stats_interval = top.positive("stats_interval", float, cfg.stats_interval)
    cfg.log_level = top.get("log_level", str, cfg.log_level).lower()
    if cfg.log_level not in ("debug", "info", "warning", "error"):
        raise ConfigError("config: `log_level` debe ser debug, info, warning o error.")
    delivery = _Table(top.get("delivery", dict, {}), "[delivery]")
    cfg.batch_max_lines = delivery.positive("batch_max_lines", int, cfg.batch_max_lines, minimum=1)
    if cfg.batch_max_lines > SERVER_MAX_LINES:
        raise ConfigError(f"[delivery]: `batch_max_lines` no puede superar {SERVER_MAX_LINES}.")
    cfg.batch_max_bytes = delivery.positive("batch_max_bytes", int, cfg.batch_max_bytes, minimum=1024)
    if cfg.batch_max_bytes > SERVER_MAX_BODY // 2:
        raise ConfigError(f"[delivery]: `batch_max_bytes` no puede superar {SERVER_MAX_BODY // 2}.")
    cfg.batch_max_wait = delivery.positive("batch_max_wait", float, cfg.batch_max_wait)
    cfg.timeout = delivery.positive("timeout", float, cfg.timeout)
    cfg.backoff_base = delivery.positive("backoff_base", float, cfg.backoff_base)
    cfg.backoff_max = delivery.positive("backoff_max", float, cfg.backoff_max)
    cfg.queue_max_bytes = int(delivery.positive("queue_max_mb", float, cfg.queue_max_bytes / 1048576) * 1048576)
    cfg.spool = delivery.get("spool", bool, cfg.spool)
    cfg.spool_max_bytes = int(delivery.positive("spool_max_mb", float, cfg.spool_max_bytes / 1048576) * 1048576)
    cfg.shutdown_timeout = delivery.positive("shutdown_timeout", float, cfg.shutdown_timeout)
    cfg.once_max_attempts = delivery.positive("once_max_attempts", int, cfg.once_max_attempts, minimum=1)
    delivery.done()
    files = _Table(top.get("files", dict, {}), "[files]")
    cfg.rotate_wait = files.get("rotate_wait", float, cfg.rotate_wait)
    cfg.glob_interval = files.positive("glob_interval", float, cfg.glob_interval)
    files.done()
    cfg.metrics = _metrics(top.get("metrics", dict, {}))

    projects = top.get("projects", list, required=True)
    if not projects:
        raise ConfigError("config: define al menos un [[projects]].")
    names = set()
    for i, raw in enumerate(projects):
        where = f"[[projects]] #{i + 1}"
        table = _Table(raw, where)
        dsn = table.get("dsn", str)
        project_url = table.get("url", str)
        if dsn:
            base, key, project_id = parse_dsn(dsn, where)
        else:
            base = None
            key = table.get("public_key", str, required=True).strip()
            project_id = table.get("project_id", int, required=True)
        if project_url:
            base = _url(project_url, where)
        base = base or url
        if not base:
            raise ConfigError(f"{where}: falta `url` (de Warden) en el proyecto o al inicio del archivo.")
        if not re.match(r"^[0-9a-fA-F]{16,64}$", key):
            raise ConfigError(f"{where}: `public_key` no parece una clave pública de Warden (32 caracteres hex).")
        name = table.get("name", str, f"project-{project_id}")
        if not re.match(r"^[A-Za-z0-9_.-]+$", name):
            raise ConfigError(f"{where}: `name` solo puede tener letras, números, _ . -")
        if name in names:
            raise ConfigError(f"{where}: el nombre de proyecto {name!r} está repetido.")
        names.add(name)
        where = f"[[projects]] {name}"
        project_labels = _labels(table.get("labels", dict), where)
        raw_metrics = table.get("metrics", dict)
        raw_sources = table.get("sources", list, [])
        if not raw_sources and raw_metrics is None:
            raise ConfigError(f"{where}: define al menos una fuente en [[projects.sources]] o [projects.metrics].")
        sources = [_source(s, f"{where} fuente #{j + 1}", j) for j, s in enumerate(raw_sources)]
        project_metrics = _project_metrics(raw_metrics, sources, where) if cfg.metrics.enabled else None
        seen = set()
        for source in sources:
            if source.name in seen:
                raise ConfigError(f"{where}: el nombre de fuente {source.name!r} está repetido.")
            seen.add(source.name)
            merged = {**labels, **project_labels, **source.labels}
            merged.setdefault("source", source.name)
            extra = 1 if source.type == "journald" else 0
            if len(merged) + extra > MAX_LABELS:
                raise ConfigError(f"{where} ({source.name}): más de {MAX_LABELS} etiquetas por stream.")
        table.done()
        cfg.projects.append(
            ProjectConfig(
                name=name,
                url=base,
                project_id=project_id,
                public_key=key.lower(),
                labels={**labels, **project_labels},
                sources=sources,
                metrics=project_metrics,
            )
        )
    top.done()
    host_project = cfg.metrics.host_project
    if host_project is not None and host_project not in names:
        raise ConfigError(f"[metrics]: `host_project` = {host_project!r} no es el nombre de ningún [[projects]].")
    return cfg


def _metrics(raw) -> MetricsConfig:
    table = _Table(raw, "[metrics]")
    m = MetricsConfig()
    m.enabled = table.get("enabled", bool, m.enabled)
    m.interval = table.positive("interval", float, m.interval, minimum=5)
    m.host = table.get("host", bool, m.host)
    m.host_project = table.get("host_project", str)
    host_name = table.get("host_name", str)
    if host_name is not None:
        host_name = host_name.strip()
        if not re.match(r"^[A-Za-z0-9_.:-]{1,100}$", host_name):
            raise ConfigError("[metrics]: `host_name` solo puede tener letras, números, _ . : - (hasta 100).")
    m.host_name = host_name
    m.root = table.get("root", str, m.root)
    m.exclude_fs = _str_list(table.get("exclude_fs", list, list(SKIP_FS)), "[metrics]", "exclude_fs")
    m.du_interval = table.positive("du_interval", float, m.du_interval, minimum=60)
    m.du_max_entries = table.positive("du_max_entries", int, m.du_max_entries, minimum=100)
    m.du_max_seconds = table.positive("du_max_seconds", float, m.du_max_seconds)
    m.systemctl = _str_list(table.get("systemctl", (list, str), m.systemctl), "[metrics]", "systemctl")
    m.queue_max_bytes = int(table.positive("queue_max_mb", float, m.queue_max_bytes / 1048576) * 1048576)
    m.spool = table.get("spool", bool, m.spool)
    m.spool_max_bytes = int(table.positive("spool_max_mb", float, m.spool_max_bytes / 1048576) * 1048576)
    postgres = _Table(table.get("postgres", dict, {}), "[metrics.postgres]")
    m.postgres = postgres.get("enabled", bool, False)
    m.psql = _str_list(postgres.get("command", (list, str), m.psql), "[metrics.postgres]", "command")
    postgres.done()
    table.done()
    return m


def _project_metrics(raw, sources: list[SourceConfig], where: str) -> ProjectMetricsConfig:
    """The project's `[projects.metrics]`; without it, units come from its journald sources."""
    where = f"{where} [projects.metrics]"
    table = _Table(raw if raw is not None else {}, where)
    pm = ProjectMetricsConfig()
    pm.enabled = table.get("enabled", bool, True)
    default_units = [u for s in sources if s.type == "journald" for u in s.units]
    pm.units = _str_list(table.get("units", (list, str), default_units), where, "units")
    if len(pm.units) > MAX_UNITS:
        raise ConfigError(f"{where}: hasta {MAX_UNITS} unidades.")
    for unit in pm.units:
        if not re.match(r"^[A-Za-z0-9@_.:*?\[\]\\-]+$", unit):
            raise ConfigError(f"{where}: nombre de unidad inválido {unit!r}.")
    vhost = table.get("nginx_vhost", str)
    if vhost is not None and not re.match(r"^[A-Za-z0-9_.:-]{1,200}$", vhost.strip()):
        raise ConfigError(f"{where}: `nginx_vhost` debe ser un nombre de host (p. ej. tienda.example.com).")
    pm.nginx_vhost = vhost.strip() if vhost else None
    pm.paths = _str_list(table.get("paths", (list, str), []), where, "paths")
    for path in pm.paths:
        if not (path.startswith("/") or os.path.isabs(path)):
            raise ConfigError(f"{where}: las rutas deben ser absolutas ({path}).")
    pm.databases = _str_list(table.get("databases", (list, str), []), where, "databases")
    for name in pm.databases:
        if not re.match(r"^[A-Za-z0-9_-]{1,63}$", name):
            raise ConfigError(f"{where}: nombre de base de datos inválido {name!r}.")
    table.done()
    return pm


def load_config(path: str) -> AgentConfig:
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        raise ConfigError(f"No existe el archivo de configuración {path}.") from None
    except PermissionError:
        raise ConfigError(f"Sin permiso para leer {path} (¿el agente corre con el usuario dueño?).") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: TOML inválido: {exc}") from None
    return parse_config(data, path)


# --- records and processing -------------------------------------------------------------------------------


@dataclass(slots=True)
class Record:
    """One log line for a stream. `line is None` means a position-only update (skipped blank / own lines)."""

    labels: tuple
    line: str | None
    meta: dict
    pos_key: tuple | None = None
    pos_val: object = None
    ts_ns: int = 0  # 0 = read time


LEVEL_ALIASES = {
    "fatal": "fatal",
    "critical": "fatal",
    "crit": "fatal",
    "emerg": "fatal",
    "emergency": "fatal",
    "alert": "fatal",
    "panic": "fatal",
    "error": "error",
    "err": "error",
    "eror": "error",
    "warning": "warn",
    "warn": "warn",
    "notice": "info",
    "info": "info",
    "information": "info",
    "informational": "info",
    "debug": "debug",
    "dbug": "debug",
    "trace": "trace",
}
_LEVEL_KV = re.compile(r"""(?i)(?:^|[\s{,"'])(?:level|lvl|severity|levelname|loglevel)["']?\s*[=:]\s*["']?([a-z]+)""")
_LEVEL_BRACKET = re.compile(r"\[(emerg|alert|crit|critical|error|err|warn|warning|notice|info|debug|trace)\]", re.I)
_LEVEL_WORD = re.compile(r"\b(FATAL|CRITICAL|CRIT|EMERG|PANIC|ERROR|ERR|WARNING|WARN|NOTICE|INFO|DEBUG|TRACE)\b")


def normalize_level(value) -> str | None:
    if value is None:
        return None
    return LEVEL_ALIASES.get(str(value).strip().lower())


def detect_level(line: str) -> str | None:
    """Fallback level: `level=error` / `"level": "warn"`, `[error]`, then an upper-case ERROR/WARN/... word."""
    head = line[:400]
    for pattern in (_LEVEL_KV, _LEVEL_BRACKET, _LEVEL_WORD):
        match = pattern.search(head)
        if match:
            level = normalize_level(match.group(1))
            if level:
                return level
    return None


_NGINX_COMBINED = re.compile(
    r'^(?P<remote>\S+) \S+ (?P<user>\S+) \[(?P<time>[^\]]+)\] "(?P<request>(?:[^"\\]|\\.)*)" (?P<status>\d{3}) '
    r"(?P<bytes>\d+|-)"
)
_NGINX_ERROR = re.compile(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \[(?P<level>[a-z]+)\]")
_LOGFMT = re.compile(r'([A-Za-z_][\w.\-]*)=("(?:[^"\\]|\\.)*"|\S*)')
_TRACE_KEYS = {"trace_id": "trace_id", "traceid": "trace_id", "traceId": "trace_id", "span_id": "span_id"}


def parse_nginx_combined(line: str) -> tuple[dict, str | None]:
    """nginx `combined` (and `main`) access log -> method, path (no query string), status, bytes; level by status."""
    match = _NGINX_COMBINED.match(line)
    if not match:
        return {}, None
    meta = {"status": match["status"]}
    request = match["request"].split(" ")
    if len(request) >= 2:
        meta["method"] = request[0][:16]
        meta["path"] = request[1].split("?", 1)[0][:256]
    if match["bytes"] != "-":
        meta["bytes"] = match["bytes"]
    request_time = _request_time(line[match.end() :])
    if request_time is not None:
        meta["request_time"] = request_time
    status = int(match["status"])
    return meta, ("error" if status >= 500 else "warn" if status >= 400 else "info")


_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_RT_KEY = re.compile(r"(?:^|\s)(?:rt|request_time)=(\d+(?:\.\d+)?)(?:\s|$)")
_RT_BARE = re.compile(r"(?:^|\s)(\d+\.\d{3})(?:\s|$)")
_NGINX_TIME = re.compile(r"\[(\d\d/[A-Za-z]{3}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4})\]")
_MONTHS = {
    m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)
}


def _request_time(rest: str) -> str | None:
    """nginx `$request_time` after the combined fields: `rt=0.123` / `request_time=0.123` (the `warden` log_format,
    see agent/README.md), else a bare `0.123` outside the quoted referer / user agent (e.g. a `main_timed` format)."""
    match = _RT_KEY.search(rest)
    if match:
        return match.group(1)
    match = _RT_BARE.search(_QUOTED.sub(" ", rest))
    return match.group(1) if match else None


def nginx_time(line: str) -> float | None:
    """Epoch seconds of nginx's `[$time_local]` (independent of the process locale), or None."""
    match = _NGINX_TIME.search(line[:200])
    if not match:
        return None
    text = match.group(1)
    month = _MONTHS.get(text[3:6])
    if month is None:
        return None
    try:
        when = datetime.datetime(
            int(text[7:11]), month, int(text[0:2]), int(text[12:14]), int(text[15:17]), int(text[18:20])
        )
        sign = -1 if text[21] == "-" else 1
        offset = sign * (int(text[22:24]) * 3600 + int(text[24:26]) * 60)
    except ValueError:
        return None
    return when.replace(tzinfo=datetime.UTC).timestamp() - offset


def parse_nginx_error(line: str) -> tuple[dict, str | None]:
    match = _NGINX_ERROR.match(line)
    return {}, (normalize_level(match["level"]) if match else None)


def _ids(source: dict) -> dict:
    meta = {}
    for key, name in _TRACE_KEYS.items():
        value = source.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{16,32}", value):
            meta[name] = value.lower()
    return meta


def parse_json(line: str) -> tuple[dict, str | None]:
    """JSON lines: level from level/levelname/severity/lvl, trace ids. Other fields stay in the line (`| json`)."""
    if not line.lstrip().startswith("{"):
        return {}, None
    try:
        data = json.loads(line)
    except ValueError:
        return {}, None
    if not isinstance(data, dict):
        return {}, None
    level = None
    for key in ("level", "levelname", "severity", "lvl", "log.level", "loglevel"):
        level = normalize_level(data.get(key)) if isinstance(data.get(key), str) else None
        if level:
            break
    return _ids(data), level


def parse_logfmt(line: str) -> tuple[dict, str | None]:
    pairs = {}
    for key, value in _LOGFMT.findall(line[:4000]):
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = value[1:-1]
        pairs.setdefault(key, value)
    level = None
    for key in ("level", "lvl", "severity", "levelname"):
        level = normalize_level(pairs.get(key))
        if level:
            break
    return _ids(pairs), level


PARSERS = {
    "nginx_combined": parse_nginx_combined,
    "nginx_error": parse_nginx_error,
    "json": parse_json,
    "logfmt": parse_logfmt,
}


def cut_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    if len(text) * 4 <= max_bytes:
        return text, False
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False
    return raw[:max_bytes].decode("utf-8", "ignore"), True


class Processor:
    """Per-source line processing: redaction (before anything else), parser, level detection."""

    def __init__(self, source: SourceConfig, secrets: list[str]):
        self.rules = list(source.redact)
        # Never ship the agent's own credentials, whatever an application writes to its logs.
        for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
            self.rules.append((re.compile(re.escape(secret), re.I), REDACTED))
        self.parser = PARSERS.get(source.parser) if source.parser else None
        self.detect = source.detect_level
        self.max_bytes = source.max_line_bytes

    def redact(self, line: str) -> str:
        for pattern, replacement in self.rules:
            line = pattern.sub(replacement, line)
        return line

    def process(self, line: str, level: str | None = None, weak_level: str | None = None) -> tuple[str, dict]:
        """(line, metadata). `level` (e.g. journald priority) wins; `weak_level` is the last resort."""
        line, truncated = cut_utf8(self.redact(line), self.max_bytes)
        meta: dict[str, str] = {}
        parsed_level = None
        if self.parser is not None:
            parsed, parsed_level = self.parser(line)
            meta.update(parsed)
        level = level or parsed_level or (detect_level(line) if self.detect else None) or weak_level
        if level:
            meta["level"] = level
        if truncated:
            meta["truncated"] = "true"
        return line, meta


# --- multiline --------------------------------------------------------------------------------------------

_TRACEBACK_STARTS = (
    "Traceback (most recent call last)",
    "During handling of the above exception",
    "The above exception was the direct cause",
)
_EXCEPTION_LINE = re.compile(r"^[A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Interrupt|Iteration)\b")


class MultilineJoiner:
    """Joins continuation lines into the previous record.

    With `start`: a line matching the regex starts a record, any other line continues it. Without it: lines starting
    with whitespace, blank lines, Python traceback headers and the final `SomeError: ...` line of a traceback continue
    the previous record. Positions: a record carries the end offset of its last line, so a pending (not yet emitted)
    record is read again after a restart.
    """

    def __init__(self, cfg: MultilineConfig, max_bytes: int):
        self.cfg, self.max_bytes = cfg, max_bytes
        self.lines: list[str] = []
        self.end = None
        self.size = 0
        self.last = 0.0

    def _continues(self, line: str) -> bool:
        if not self.lines:
            return False
        if self.cfg.start is not None:
            return not self.cfg.start.search(line)
        if line.strip() == "" or line[:1] in (" ", "\t") or line.startswith(_TRACEBACK_STARTS):
            return True
        previous = self.lines[-1]
        return bool(_EXCEPTION_LINE.match(line)) and previous[:1] in (" ", "\t")

    def _take(self):
        text = "\n".join(self.lines).rstrip()
        out = (text, self.end)
        self.lines, self.end, self.size = [], None, 0
        return out

    def feed(self, line: str, end, now: float) -> list:
        out = []
        if self._continues(line) and len(self.lines) < self.cfg.max_lines and self.size + len(line) < self.max_bytes:
            self.lines.append(line)
            self.size += len(line) + 1
        else:
            if self.lines:
                out.append(self._take())
            self.lines, self.size = [line], len(line)
        self.end = end
        self.last = now
        return out

    def flush(self, now: float, force: bool = False) -> list:
        if self.lines and (force or now - self.last >= self.cfg.timeout):
            return [self._take()]
        return []

    @property
    def pending(self) -> bool:
        return bool(self.lines)


# --- sources ----------------------------------------------------------------------------------------------


class Source:
    """A producer of log records for one project. Subclasses: FileSource, JournaldSource (metrics: MetricsSource)."""

    kind = "base"

    def __init__(self, sid: str, cfg: SourceConfig, labels: dict, processor: Processor, state: State, agent_cfg):
        self.sid, self.cfg, self.processor, self.state, self.agent_cfg = sid, cfg, processor, state, agent_cfg
        self.base_labels = dict(labels)
        self.labels_key = tuple(sorted(self.base_labels.items()))
        self.once = False
        self._warned: set = set()

    def warn_once(self, key, message: str, *args) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message, *args)

    def start(self, once: bool) -> None:
        self.once = once

    def poll(self, now: float) -> tuple[list[Record], bool]:
        """New records (non-blocking) and whether more data is ready right away."""
        raise NotImplementedError

    def exhausted(self) -> bool:
        """`--once`: nothing left to read."""
        return True

    def finish(self, now: float) -> list[Record]:
        """`--once` end: records still held back (pending multiline)."""
        return []

    def stop(self) -> None:
        pass

    def keep_state(self) -> set:
        """State keys still relevant (for pruning)."""
        return set()


def classify(prev_dev: int, prev_ino: int, read_pos: int, st) -> str:
    """What happened to a followed path since the last poll.

    `missing` (deleted / renamed away, nothing new yet), `replaced` (a different file now lives at the path:
    rename + create rotation), `truncated` (same file, smaller than what was read: copytruncate), `same`.
    """
    if st is None:
        return "missing"
    if prev_ino and (st.st_ino != prev_ino or st.st_dev != prev_dev):
        return "replaced"
    if st.st_size < read_pos:
        return "truncated"
    return "same"


def _stat(path: str):
    try:
        return os.stat(path)
    except OSError:
        return None


def excluded(path: str, patterns: list[str]) -> bool:
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(path, p) for p in patterns)


def _digest(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def find_by_inode(directory: str, dev: int, ino: int, exclude: str) -> str | None:
    """A file of `directory` with the given identity (where a rotated file went while the agent was stopped)."""
    if not ino:
        return None
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return None
    for entry in entries:
        try:
            if entry.path == exclude or not entry.is_file(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if st.st_ino == ino and st.st_dev == dev:
            return entry.path
    return None


class TailedFile:
    """One followed path (tail -F): follows appends, survives rename+create and copytruncate rotations."""

    def __init__(self, path: str, source: FileSource):
        self.path = path  # the path matched by the glob = the state key
        self.source = source
        self.fh = None
        self.open_path = path
        self.dev = self.ino = 0
        self.pos = 0  # offset of the next byte to read in the open file
        self.buf = bytearray()  # bytes of an incomplete line (the file offset of buf[0] is pos - len(buf))
        self.skipping = False  # discarding the rest of an over-long line
        self.head_len = 0
        self.head_hash = ""
        self.last_size = -1
        self.rotated: str | None = None  # None | "missing" | "replaced"
        self.reopen = True  # after draining a rotated file, open the path again
        self.eof_at: float | None = None
        self.closed = False
        multiline = source.cfg.multiline
        self.joiner = MultilineJoiner(multiline, source.cfg.max_line_bytes) if multiline else None

    # identity / opening

    def position(self, offset: int) -> dict:
        return {"dev": self.dev, "ino": self.ino, "offset": offset, "head_len": self.head_len, "head": self.head_hash}

    def _open(self, path: str, start) -> None:
        fh = open(path, "rb")  # noqa: SIM115 - kept open to follow the file across rotations
        try:
            st = os.fstat(fh.fileno())
        except OSError:
            fh.close()
            raise
        self._close()
        self.fh, self.open_path = fh, path
        self.dev, self.ino = st.st_dev, st.st_ino
        self.buf = bytearray()
        self.skipping = False
        self.head_len, self.head_hash = 0, ""
        self.last_size = st.st_size
        self.eof_at = None
        if start == "end":
            self.pos = st.st_size
            if st.st_size:
                fh.seek(st.st_size - 1)
                self.skipping = fh.read(1) != b"\n"  # do not ship the tail of a half-written line
        else:
            self.pos = min(int(start), st.st_size)
            if self.pos:
                fh.seek(self.pos - 1)
                self.skipping = fh.read(1) != b"\n"
        self._capture_head(st.st_size)

    def _close(self) -> None:
        if self.fh is not None:
            try:
                self.fh.close()
            except OSError:
                pass
        self.fh = None

    def _head_bytes(self, length: int) -> bytes:
        self.fh.seek(0)
        return self.fh.read(length)

    def _capture_head(self, size: int) -> None:
        if not self.head_len and size >= HEAD_BYTES and self.fh is not None:
            head = self._head_bytes(HEAD_BYTES)
            if len(head) == HEAD_BYTES:
                self.head_len, self.head_hash = HEAD_BYTES, _digest(head)

    def open_initial(self, saved: dict | None, initial: bool) -> None:
        """Open according to the saved position, `from_beginning`, or (files appearing later) from the start."""
        st = _stat(self.path)
        if st is None:
            raise FileNotFoundError(self.path)
        if saved:
            dev, ino, offset = saved.get("dev", 0), saved.get("ino", 0), int(saved.get("offset", 0))
            same = not ino or (st.st_dev == dev and st.st_ino == ino)
            if same:
                self._open(self.path, 0)
                head_len, head = int(saved.get("head_len") or 0), saved.get("head") or ""
                fingerprint_ok = not head_len or _digest(self._head_bytes(head_len)) == head
                if fingerprint_ok and st.st_size >= offset:
                    self._open(self.path, offset)
                else:
                    log.info("%s cambió mientras el agente estaba detenido; se lee desde el inicio", self.path)
                return
            rotated = find_by_inode(os.path.dirname(self.path), dev, ino, self.path)
            rotated_st = _stat(rotated) if rotated else None
            if rotated and rotated_st and rotated_st.st_size > offset:
                log.info("%s rotó mientras el agente estaba detenido; se termina de leer %s", self.path, rotated)
                self._open(rotated, offset)
                self.rotated, self.reopen = "replaced", True
                return
            self._open(self.path, 0)
            return
        if initial:
            self._open(self.path, 0 if self.source.cfg.from_beginning else "end")
        else:
            self._open(self.path, 0)

    # reading

    def _emit_line(self, raw: bytes, end: int, now: float, out: list, truncated: bool = False) -> None:
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        text = raw.decode(self.source.cfg.encoding, "replace")
        if self.joiner is None:
            out.append((text, end, truncated))
            return
        # Records must leave in offset order: a cut line first flushes the pending multiline record.
        joined = self.joiner.flush(now, force=True) if truncated else self.joiner.feed(text, end, now)
        out.extend((joined_text, joined_end, False) for joined_text, joined_end in joined)
        if truncated:
            out.append((text, end, True))

    def _read(self, now: float, budget: int, out: list) -> int:
        self.fh.seek(self.pos)
        data = self.fh.read(budget)
        if not data:
            return 0
        base = self.pos - len(self.buf)  # file offset of chunk[0]
        self.pos += len(data)
        chunk = bytes(self.buf) + data if self.buf else data
        self.buf = bytearray()
        limit = self.source.cfg.max_line_bytes
        index = 0
        while True:
            newline = chunk.find(b"\n", index)
            if newline < 0:
                break
            end = base + newline + 1
            if self.skipping:
                self.skipping = False
                if self.joiner is None:
                    out.append((None, end, False))  # position-only: the rest of a cut line
            elif newline - index > limit:
                self._emit_line(chunk[index : index + limit], end, now, out, truncated=True)
            else:
                self._emit_line(chunk[index:newline], end, now, out)
            index = newline + 1
        rest = chunk[index:]
        if self.skipping:
            rest = b""
        elif len(rest) > limit:
            # An over-long line without newline yet: ship the first `limit` bytes, discard until the newline. Its
            # position stays at the line start, so a restart may ship the cut part again (at-least-once).
            self._emit_line(rest[:limit], base + index, now, out, truncated=True)
            self.skipping = True
            rest = b""
        self.buf = bytearray(rest)
        return len(data)

    def _finish_rotated(self, now: float, out: list) -> None:
        """The rotated (old) file is fully read: ship its unterminated last line, then follow the new file."""
        if self.buf and not self.skipping:
            self._emit_line(bytes(self.buf), self.pos, now, out)
        self.buf = bytearray()
        if self.joiner is not None:
            out.extend((text, end, False) for text, end in self.joiner.flush(now, force=True))
        self._close()
        if self.reopen and _stat(self.path) is not None:
            try:
                self._open(self.path, 0)
                self.rotated = None
                return
            except OSError as exc:
                log.warning("No se pudo abrir %s: %s", self.path, exc)
        self.closed = True

    def poll(self, now: float, budget: int) -> tuple[list, bool]:
        """[(text | None, end offset, truncated)], more data ready."""
        out: list = []
        if self.fh is None:
            self.closed = True
            return out, False
        st = _stat(self.path)
        if self.rotated is None:
            action = classify(self.dev, self.ino, self.pos, st)
            if action == "same" and st is not None and st.st_size != self.last_size and self.head_len:
                if st.st_size >= self.head_len and _digest(self._head_bytes(self.head_len)) != self.head_hash:
                    action = "truncated"  # truncated and rewritten past our offset
            if action == "truncated":
                log.info("%s fue truncado (copytruncate); se lee desde el inicio", self.path)
                if self.joiner is not None:
                    out.extend((text, end, False) for text, end in self.joiner.flush(now, force=True))
                self.pos, self.buf, self.skipping = 0, bytearray(), False
                self.head_len, self.head_hash = 0, ""
            elif action in ("missing", "replaced"):
                self.rotated, self.reopen = action, True
                self.eof_at = None
        if st is not None:
            self.last_size = st.st_size
        try:
            read = self._read(now, budget, out)
        except OSError as exc:
            self.source.warn_once(("read", self.path), "Error leyendo %s: %s", self.path, exc)
            read = 0
        if self.rotated is None:
            self._capture_head(st.st_size if st is not None else 0)
            if self.joiner is not None and not read:
                out.extend((text, end, False) for text, end in self.joiner.flush(now, force=False))
            return out, read >= budget
        # Rotated: keep reading the old file until it has been quiet for `rotate_wait` (the writer may still be
        # flushing to it before reopening), then switch to the new file.
        if read:
            self.eof_at = None
            return out, read >= budget
        if self.rotated == "replaced" or st is not None:
            self.rotated = "replaced"
        if self.eof_at is None:
            self.eof_at = now
        wait = 0.0 if self.source.once else self.source.agent_cfg.rotate_wait
        if now - self.eof_at >= wait:
            if self.rotated == "missing" and st is None:
                self.reopen = False
            self._finish_rotated(now, out)
            return out, not self.closed
        return out, False

    def finish(self, now: float) -> list:
        if self.joiner is None:
            return []
        return [(text, end, False) for text, end in self.joiner.flush(now, force=True)]

    def busy(self) -> bool:
        return self.rotated is not None


class FileSource(Source):
    kind = "file"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.files: dict[str, TailedFile] = {}
        self.scanned = False
        self.next_scan = 0.0
        self.idle = False

    def _scan(self) -> None:
        initial = not self.scanned
        self.scanned = True
        for pattern in self.cfg.paths:
            for path in sorted(glob.glob(pattern, recursive=True)):
                if path in self.files or excluded(path, self.cfg.exclude) or not os.path.isfile(path):
                    continue
                if len(self.files) >= MAX_FILES_PER_SOURCE:
                    self.warn_once("max", "%s: más de %d archivos; se ignoran", self.sid, MAX_FILES_PER_SOURCE)
                    return
                tailed = TailedFile(path, self)
                try:
                    tailed.open_initial(self.state.file(self.sid, path), initial)
                except PermissionError:
                    self.warn_once(
                        ("perm", path),
                        "Sin permiso para leer %s (agrega el usuario del agente al grupo dueño, p. ej. adm)",
                        path,
                    )
                    continue
                except OSError as exc:
                    self.warn_once(("open", path), "No se pudo abrir %s: %s", path, exc)
                    continue
                self._warned.discard(("perm", path))
                self.files[path] = tailed
                log.debug("%s: siguiendo %s desde el byte %d", self.sid, path, tailed.pos)
        if initial and not self.files:
            self.warn_once("nofiles", "%s: ningún archivo coincide con %s (se reintenta)", self.sid, self.cfg.paths)

    def _records(self, tailed: TailedFile, items: list) -> list[Record]:
        records = []
        for text, end, truncated in items:
            key = ("file", self.sid, tailed.path)
            value = tailed.position(end)
            if text is None or not text.strip():
                records.append(Record(self.labels_key, None, {}, key, value))
                continue
            line, meta = self.processor.process(text)
            meta["filename"] = tailed.path
            if truncated:
                meta["truncated"] = "true"
            records.append(Record(self.labels_key, line, meta, key, value))
        return records

    def poll(self, now: float) -> tuple[list[Record], bool]:
        if now >= self.next_scan:
            self._scan()
            self.next_scan = now + self.agent_cfg.glob_interval
        records: list[Record] = []
        more = False
        for path, tailed in list(self.files.items()):
            items, tailed_more = tailed.poll(now, READ_CHUNK)
            records.extend(self._records(tailed, items))
            more = more or tailed_more
            if tailed.closed:
                log.debug("%s: %s ya no existe; se deja de seguir", self.sid, path)
                del self.files[path]
        self.idle = not records and not more and not any(t.busy() for t in self.files.values())
        return records, more

    def exhausted(self) -> bool:
        return self.scanned and self.idle

    def finish(self, now: float) -> list[Record]:
        records = []
        for tailed in self.files.values():
            records.extend(self._records(tailed, tailed.finish(now)))
        return records

    def stop(self) -> None:
        for tailed in self.files.values():
            tailed._close()

    def keep_state(self) -> set:
        return set(self.files)


PRIORITY_LEVELS = {0: "fatal", 1: "fatal", 2: "fatal", 3: "error", 4: "warn", 5: "info", 6: "info", 7: "debug"}


def _journal_text(value) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if value and all(isinstance(v, int) for v in value):
            return bytes(v & 0xFF for v in value).decode("utf-8", "replace")
        if value and isinstance(value[0], str):
            return value[0]
    if value is None:
        return None
    return str(value)


class JournaldSource(Source):
    """`journalctl --output=json [--follow] --unit=…` with our own saved cursor (`--after-cursor`)."""

    kind = "journald"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.queue: queue.Queue = queue.Queue(maxsize=JOURNAL_BATCH * 4)
        self.proc: subprocess.Popen | None = None
        self.restart_at = 0.0
        self.done = False
        self.stopping = False
        saved = self.state.journal(self.sid)
        self.cursor = saved.get("cursor")
        self.since = saved.get("since")
        self.units = set(self.cfg.units)

    def start(self, once: bool) -> None:
        super().start(once)
        if not self.cursor and not self.cfg.from_beginning and not self.since:
            # First run: ship what is logged from now on; remembered so a restart before the first entry loses nothing.
            self.since = int(time.time())
            self.state.set_journal_since(self.sid, self.since)

    def command(self) -> list[str]:
        cmd = list(self.cfg.journalctl) + ["--output=json", "--no-pager", "--quiet"]
        cmd += [f"--unit={unit}" for unit in self.cfg.units]
        if self.cursor:
            cmd += [f"--after-cursor={self.cursor}", "--lines=all"]
        elif self.since and not self.cfg.from_beginning:
            cmd += [f"--since=@{int(self.since)}", "--lines=all"]
        else:
            cmd += ["--lines=all"]
        if not self.once:
            cmd.append("--follow")
        return cmd

    def _spawn(self, now: float) -> None:
        cmd = self.command()
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        except OSError as exc:
            self.warn_once("spawn", "%s: no se pudo ejecutar %s: %s", self.sid, cmd[0], exc)
            self.restart_at = now + 30
            if self.once:
                self.done = True
            return
        self._warned.discard("spawn")
        self.proc = proc
        threading.Thread(target=self._pump, args=(proc,), name=f"journal-{self.sid}", daemon=True).start()
        threading.Thread(target=self._errors, args=(proc,), name=f"journal-err-{self.sid}", daemon=True).start()

    def _pump(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            while not self.stopping:
                try:
                    self.queue.put(raw, timeout=0.5)
                    break
                except queue.Full:
                    continue
            if self.stopping:
                return
        while not self.stopping:
            try:
                self.queue.put(None, timeout=0.5)
                return
            except queue.Full:
                continue

    def _errors(self, proc: subprocess.Popen) -> None:
        for raw in proc.stderr:
            text = raw.decode("utf-8", "replace").strip()
            if text:
                self.warn_once(("stderr", text[:80]), "%s: journalctl: %s", self.sid, text[:300])

    def poll(self, now: float) -> tuple[list[Record], bool]:
        if self.proc is None and not self.done and now >= self.restart_at:
            self._spawn(now)
        records: list[Record] = []
        while len(records) < JOURNAL_BATCH:
            try:
                raw = self.queue.get_nowait()
            except queue.Empty:
                break
            if raw is None:
                code = self.proc.wait() if self.proc else 0
                self.proc = None
                if self.once:
                    self.done = True
                    if code:
                        log.warning("%s: journalctl terminó con código %s", self.sid, code)
                elif not self.stopping:
                    log.warning("%s: journalctl terminó (código %s); se reinicia en 5 s", self.sid, code)
                    self.restart_at = now + 5
                break
            record = self._record(raw)
            if record is not None:
                records.append(record)
        return records, not self.queue.empty()

    def _record(self, raw: bytes) -> Record | None:
        try:
            entry = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(entry, dict):
            return None
        cursor = entry.get("__CURSOR")
        if not isinstance(cursor, str):
            return None
        self.cursor = cursor
        key, value = ("journald", self.sid), {"cursor": cursor}
        unit = _journal_text(entry.get("_SYSTEMD_UNIT")) or ""
        if unit not in self.units and _journal_text(entry.get("UNIT")) in self.units:
            unit = _journal_text(entry.get("UNIT"))
        message = _journal_text(entry.get("MESSAGE"))
        if unit == SELF_UNIT or not message or not message.strip():
            return Record(self.labels_key, None, {}, key, value)
        try:
            priority = int(_journal_text(entry.get("PRIORITY")) or 6)
        except ValueError:
            priority = 6
        # Services writing to stdout get priority 6 for everything: then the line itself decides (ERROR, WARN...).
        strong = PRIORITY_LEVELS.get(priority) if priority != 6 else None
        line, meta = self.processor.process(message, level=strong, weak_level="info")
        try:
            ts_ns = int(entry.get("__REALTIME_TIMESTAMP")) * 1000
        except (TypeError, ValueError):
            ts_ns = 0
        labels = dict(self.base_labels)
        if unit:
            labels["unit"] = unit[:MAX_LABEL_VALUE]
        return Record(tuple(sorted(labels.items())), line, meta, key, value, ts_ns)

    def exhausted(self) -> bool:
        return self.done and self.queue.empty()

    def stop(self) -> None:
        self.stopping = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def keep_state(self) -> set:
        return {"journald"}


SOURCE_TYPES: dict[str, type[Source]] = {"file": FileSource, "journald": JournaldSource}


# --- state ------------------------------------------------------------------------------------------------


def atomic_write(path: str, data: bytes) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    if os.name == "posix":
        try:
            fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass


class State:
    """Positions persisted in `<state_dir>/state.json` (written atomically: tmp + fsync + rename)."""

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.dirty = False
        self.files: dict[str, dict[str, dict]] = {}
        self.journals: dict[str, dict] = {}
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.files = data.get("files") or {}
            self.journals = data.get("journald") or {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            log.warning("Estado ilegible en %s (%s); se empieza de cero", path, exc)
            try:
                os.replace(path, f"{path}.corrupt")
            except OSError:
                pass

    def file(self, sid: str, path: str) -> dict | None:
        with self.lock:
            return dict(self.files.get(sid, {}).get(path) or {}) or None

    def journal(self, sid: str) -> dict:
        with self.lock:
            return dict(self.journals.get(sid) or {})

    def set_journal_since(self, sid: str, since: int) -> None:
        with self.lock:
            self.journals.setdefault(sid, {})["since"] = since
            self.dirty = True

    def apply(self, positions: dict) -> None:
        with self.lock:
            for key, value in positions.items():
                if key[0] == "file":
                    self.files.setdefault(key[1], {})[key[2]] = value
                elif key[0] == "journald":
                    self.journals.setdefault(key[1], {}).update(value)
                self.dirty = True

    def prune(self, keep: dict[str, set]) -> None:
        """Drop positions of sources no longer configured and of files that are gone and not followed."""
        with self.lock:
            for sid in list(self.files):
                if sid not in keep:
                    del self.files[sid]
                    self.dirty = True
                    continue
                for path in list(self.files[sid]):
                    if path not in keep[sid] and not os.path.exists(path):
                        del self.files[sid][path]
                        self.dirty = True
            for sid in list(self.journals):
                if sid not in keep:
                    del self.journals[sid]
                    self.dirty = True

    def save(self, force: bool = False) -> None:
        with self.lock:
            if not self.dirty and not force:
                return
            data = json.dumps({"version": 1, "files": self.files, "journald": self.journals}, indent=1)
            self.dirty = False
        try:
            atomic_write(self.path, data.encode("utf-8"))
        except OSError as exc:
            with self.lock:
                self.dirty = True
            log.error("No se pudo guardar el estado en %s: %s", self.path, exc)


class CommitTracker:
    """Applies batch positions to the state strictly in batch order, once each batch is settled."""

    def __init__(self, apply):
        self.apply = apply
        self.lock = threading.Lock()
        self.next_seq = 1
        self.next_commit = 1
        self.settled: dict[int, dict] = {}

    def new_seq(self) -> int:
        with self.lock:
            seq = self.next_seq
            self.next_seq += 1
            return seq

    def done(self, seq: int, positions: dict) -> None:
        with self.lock:
            self.settled[seq] = positions
            while self.next_commit in self.settled:
                self.apply(self.settled.pop(self.next_commit))
                self.next_commit += 1


# --- delivery ---------------------------------------------------------------------------------------------


class Stats:
    NAMES = ("read", "sent", "sent_bytes", "retries", "rejected", "dropped", "spooled")

    def __init__(self):
        self.lock = threading.Lock()
        self.values = dict.fromkeys(self.NAMES, 0)

    def add(self, name: str, amount: int = 1) -> None:
        with self.lock:
            self.values[name] += amount

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.values)


@dataclass
class Batch:
    seq: int
    payload: bytes  # gzip-compressed Loki JSON push
    lines: int
    positions: dict


class Batcher:
    """Groups records into streams; a batch closes at `batch_max_lines`, `batch_max_bytes` or `batch_max_wait`."""

    def __init__(self, cfg: AgentConfig, tracker: CommitTracker):
        self.cfg, self.tracker = cfg, tracker
        self.streams: dict[tuple, list] = {}
        self.lines = 0
        self.bytes = 0
        self.first_at: float | None = None
        self.positions: dict = {}
        self.last_ts = 0

    def add(self, record: Record, now: float) -> Batch | None:
        if self.first_at is None:
            self.first_at = now
        if record.pos_key is not None:
            self.positions[record.pos_key] = record.pos_val
        if record.line is None:
            return None
        ts = record.ts_ns or max(time.time_ns(), self.last_ts + 1)
        if not record.ts_ns:
            self.last_ts = ts
        value = [str(ts), record.line, record.meta] if record.meta else [str(ts), record.line]
        self.streams.setdefault(record.labels, []).append(value)
        self.lines += 1
        self.bytes += len(record.line) + 40 + sum(len(k) + len(str(v)) + 6 for k, v in record.meta.items())
        if self.lines >= self.cfg.batch_max_lines or self.bytes >= self.cfg.batch_max_bytes:
            return self.flush()
        return None

    def due(self, now: float) -> bool:
        return self.first_at is not None and now - self.first_at >= self.cfg.batch_max_wait

    def flush(self) -> Batch | None:
        if self.first_at is None:
            return None
        streams, lines, positions = self.streams, self.lines, self.positions
        self.streams, self.lines, self.bytes, self.first_at, self.positions = {}, 0, 0, None, {}
        seq = self.tracker.new_seq()
        if not lines:
            self.tracker.done(seq, positions)  # only positions moved (blank or skipped lines)
            return None
        return Batch(seq, encode_push(streams), lines, positions)


def encode_push(streams: dict[tuple, list]) -> bytes:
    body = {"streams": [{"stream": dict(labels), "values": values} for labels, values in streams.items()]}
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, compresslevel=6)


class Spool:
    """Bounded on-disk queue of compressed batches: `<state_dir>/spool/<project>/<run>-<seq>-<lines>.json.gz`.

    Files sort in delivery order (agent start time, then batch sequence), whatever order they were written in. When
    the size limit is exceeded the oldest files are deleted (counted as dropped).
    """

    def __init__(self, directory: str, max_bytes: int, stats: Stats):
        self.directory, self.max_bytes, self.stats = directory, max_bytes, stats
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self.lock = threading.Lock()
        self.run = time.time_ns()
        self.counter = itertools.count(1)
        self.entries: list[tuple[str, int, int]] = []  # (path, size, lines), sorted by path
        self.total = 0
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if name.endswith(".tmp"):
                _remove(path)
            elif name.endswith(".json.gz"):
                size = os.path.getsize(path)
                self.entries.append((path, size, _spool_lines(name)))
                self.total += size
        self._enforce()

    def put(self, payload: bytes, lines: int, seq: int | None = None) -> bool:
        if len(payload) > self.max_bytes:
            self.stats.add("dropped", lines)
            log.error("Lote de %d líneas más grande que el spool; se descarta", lines)
            return False
        order = seq if seq is not None else next(self.counter)
        name = f"{self.run:020d}-{order:012d}-{lines}.json.gz"
        path = os.path.join(self.directory, name)
        try:
            atomic_write(path, payload)
        except OSError as exc:
            self.stats.add("dropped", lines)
            log.error("No se pudo escribir el spool %s: %s", path, exc)
            return False
        with self.lock:
            bisect.insort(self.entries, (path, len(payload), lines))
            self.total += len(payload)
            self._enforce()
        self.stats.add("spooled", lines)
        return True

    def _enforce(self) -> None:
        while self.total > self.max_bytes and self.entries:
            path, size, lines = self.entries.pop(0)
            self.total -= size
            _remove(path)
            self.stats.add("dropped", lines)
            log.warning("Spool lleno (%d MB): se descartan las %d líneas más antiguas", self.max_bytes >> 20, lines)

    def head(self) -> tuple[str, int] | None:
        with self.lock:
            return (self.entries[0][0], self.entries[0][2]) if self.entries else None

    def read(self, path: str) -> bytes | None:
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            self.remove(path)
            return None

    def remove(self, path: str) -> None:
        with self.lock:
            for i, entry in enumerate(self.entries):
                if entry[0] == path:
                    del self.entries[i]
                    self.total -= entry[1]
                    break
        _remove(path)

    def __len__(self) -> int:
        with self.lock:
            return len(self.entries)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _spool_lines(name: str) -> int:
    try:
        return int(name.split(".", 1)[0].rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirected POST would lose its body: report it instead
        return None


@dataclass
class Response:
    status: int | None  # None = network error
    detail: str = ""
    retry_after: float | None = None


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - time.time())


class WardenClient:
    def __init__(self, project: ProjectConfig, timeout: float, url: str | None = None):
        self.project, self.timeout = project, timeout
        self.url = url or project.push_url
        self.opener = urllib.request.build_opener(_NoRedirect())

    def push(self, payload: bytes) -> Response:
        request = urllib.request.Request(
            self.url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "Authorization": self.project.authorization(),
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                response.read(4096)
                return Response(response.status)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(4096).decode("utf-8", "replace")
            except OSError:
                body = ""
            detail = body
            try:
                detail = json.loads(body).get("detail") or body
            except (ValueError, AttributeError):
                pass
            if 300 <= exc.code < 400:
                detail = f"Warden redirige a {exc.headers.get('Location', '?')} (¿http en vez de https?)"
            return Response(exc.code, str(detail)[:300], parse_retry_after(exc.headers.get("Retry-After")))
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            return Response(None, str(reason)[:300])


def retryable(status: int | None) -> bool:
    return status is None or status in (408, 425, 429) or status >= 500


class Shipper:
    """Delivery thread of one project: spool first (older), then the in-memory queue; retries with backoff.

    Logs use the defaults. Metrics use their own endpoint, a smaller memory queue and spool (`[metrics]`), and
    `drop_oldest`: without a spool the oldest samples are dropped instead of pausing the readers, so under pressure
    metrics are lost before logs."""

    def __init__(
        self,
        project: ProjectConfig,
        cfg: AgentConfig,
        tracker: CommitTracker,
        stats: Stats,
        once: bool,
        *,
        url: str | None = None,
        spool: bool | None = None,
        spool_dir: str | None = None,
        spool_max: int | None = None,
        queue_max: int | None = None,
        noun: str = "líneas",
        drop_oldest: bool = False,
    ):
        self.project, self.cfg, self.tracker, self.stats, self.once = project, cfg, tracker, stats, once
        self.client = WardenClient(project, cfg.timeout, url)
        self.noun, self.drop_oldest = noun, drop_oldest
        self.queue_max = queue_max or cfg.queue_max_bytes
        self.spool = None
        if cfg.spool if spool is None else spool:
            directory = spool_dir or os.path.join(cfg.state_dir, "spool", project.name)
            self.spool = Spool(directory, spool_max or cfg.spool_max_bytes, stats)
        self.queue: collections.deque[Batch] = collections.deque()
        self.queued_bytes = 0
        self.cond = threading.Condition()
        self.stopping = False
        self.deadline = float("inf")
        self.failed = False
        # Set when Warden answers 404 to metrics (an older Warden): pause instead of failing every batch.
        self.unsupported_until = 0.0
        self.thread = threading.Thread(target=self._run, name=f"ship-{project.name}", daemon=True)
        self.random = random.Random()

    def start(self) -> None:
        self.thread.start()

    def submit(self, batch: Batch) -> None:
        with self.cond:
            self.queue.append(batch)
            self.queued_bytes += len(batch.payload)
            # Memory bound: older batches overflow to the disk spool (without spool the reader pauses: is_full()).
            while self.queued_bytes > self.queue_max and len(self.queue) > 1:
                if self.spool is not None:
                    self._spill(self.queue.popleft())
                elif self.drop_oldest:
                    old = self.queue.popleft()
                    self.queued_bytes -= len(old.payload)
                    self.stats.add("dropped", old.lines)
                    self.tracker.done(old.seq, old.positions)
                else:
                    break
            self.cond.notify()

    def _spill(self, batch: Batch) -> None:
        self.queued_bytes -= len(batch.payload)
        self.spool.put(batch.payload, batch.lines, batch.seq)  # on failure the lines are counted as dropped
        self.tracker.done(batch.seq, batch.positions)

    def is_full(self) -> bool:
        with self.cond:
            return self.spool is None and not self.drop_oldest and self.queued_bytes >= self.queue_max

    def pending(self) -> tuple[int, int]:
        with self.cond:
            lines = sum(b.lines for b in self.queue)
        spooled = self.spool.total if self.spool is not None else 0
        return lines, spooled

    def stop(self, timeout: float) -> None:
        with self.cond:
            self.stopping = True
            self.deadline = time.monotonic() + timeout
            self.cond.notify_all()

    def join(self, timeout: float | None = None) -> None:
        self.thread.join(timeout)

    def _next(self):
        with self.cond:
            while True:
                head = self.spool.head() if self.spool is not None else None
                if head is not None:
                    return "spool", head
                if self.stopping and time.monotonic() > self.deadline:
                    return None
                if self.queue:
                    batch = self.queue.popleft()
                    self.queued_bytes -= len(batch.payload)
                    return "memory", batch
                if self.stopping:
                    return None
                self.cond.wait(1.0)

    def _run(self) -> None:
        try:
            while True:
                item = self._next()
                if item is None:
                    if self.queue:
                        self._abandon()
                    return
                if not self._deliver(*item):
                    self._abandon()
                    return
        except Exception:  # never die silently
            log.exception("[%s] error inesperado en el envío", self.project.name)
            self.failed = True
            self._abandon()

    def _abandon(self) -> None:
        """Giving up (`--once` attempts or shutdown deadline): spool what is left, or leave it unconfirmed."""
        self.failed = True
        with self.cond:
            batches = list(self.queue)
            self.queue.clear()
            self.queued_bytes = 0
        for batch in batches:
            if self.spool is not None:
                self._spill(batch)

    def _backoff(self, attempt: int) -> float:
        delay = min(self.cfg.backoff_max, self.cfg.backoff_base * (2 ** min(attempt - 1, 20)))
        return self.random.uniform(delay / 2, delay)

    def _wait(self, delay: float) -> bool:
        """Sleep `delay` seconds; False when the shutdown deadline does not leave time for another attempt."""
        end = time.monotonic() + delay
        with self.cond:
            while True:
                now = time.monotonic()
                if self.stopping and end > self.deadline:
                    return False
                if now >= end:
                    return True
                self.cond.wait(min(end - now, 0.5))

    def _deliver(self, kind: str, item) -> bool:
        """Deliver one batch (memory) or spool file; False = give up."""
        attempt = 0
        name = self.project.name
        while True:
            if kind == "spool":
                path, lines = item
                payload = self.spool.read(path)
                if payload is None:
                    return True
            else:
                payload, lines = item.payload, item.lines
            response = self.client.push(payload)
            status = response.status
            if status is not None and 200 <= status < 300:
                self.stats.add("sent", lines)
                self.stats.add("sent_bytes", len(payload))
                if attempt:
                    log.info("[%s] Warden vuelve a aceptar %s", name, self.noun)
                self._settle(kind, item)
                return True
            if not retryable(status):
                self.stats.add("rejected", lines)
                if status == 404 and self.drop_oldest:
                    if time.monotonic() >= self.unsupported_until:
                        log.warning(
                            "[%s] Warden no recibe métricas en %s (404: ¿Warden sin actualizar?); "
                            "se reintenta en 1 hora",
                            name,
                            self.client.url,
                        )
                    self.unsupported_until = time.monotonic() + 3600
                else:
                    log.error(
                        "[%s] Warden rechazó un lote de %d %s (HTTP %s): %s. Se descarta.",
                        name,
                        lines,
                        self.noun,
                        status,
                        response.detail or "-",
                    )
                self._settle(kind, item)
                return True
            attempt += 1
            self.stats.add("retries")
            if kind == "memory" and self.spool is not None and self.spool.put(item.payload, item.lines, item.seq):
                # Durable now: confirm its positions, keep retrying from the spool.
                self.tracker.done(item.seq, item.positions)
                kind, item = "spool", (self.spool.head() or (None, lines))
                if item[0] is None:
                    return True
            delay = response.retry_after if response.retry_after is not None else self._backoff(attempt)
            delay = min(delay, max(self.cfg.backoff_max, 300.0))
            what = f"HTTP {status}" if status is not None else f"error de red ({response.detail})"
            if attempt == 1 or attempt % 10 == 0:
                log.warning(
                    "[%s] %s al enviar %d %s; reintento %d en %.1f s", name, what, lines, self.noun, attempt, delay
                )
            if self.once and attempt >= self.cfg.once_max_attempts:
                log.error("[%s] no se pudo entregar tras %d intentos (%s)", name, attempt, what)
                return False
            if not self._wait(delay):
                log.warning("[%s] apagado: quedan lotes sin enviar (%s)", name, what)
                return False

    def _settle(self, kind: str, item) -> None:
        if kind == "spool":
            self.spool.remove(item[0])
        else:
            self.tracker.done(item.seq, item.positions)


class LokiSink:
    """Sink for log records: batcher (reader thread) + shipper (its own thread)."""

    def __init__(self, project: ProjectConfig, cfg: AgentConfig, tracker: CommitTracker, stats: Stats, once: bool):
        self.batcher = Batcher(cfg, tracker)
        self.shipper = Shipper(project, cfg, tracker, stats, once)

    def add(self, record: Record, now: float) -> None:
        batch = self.batcher.add(record, now)
        if batch is not None:
            self.shipper.submit(batch)

    def tick(self, now: float) -> None:
        if self.batcher.due(now):
            self.flush()

    def flush(self) -> None:
        batch = self.batcher.flush()
        if batch is not None:
            self.shipper.submit(batch)

    def full(self) -> bool:
        return self.shipper.is_full()


# --- metrics ----------------------------------------------------------------------------------------------
#
# A collector thread measures the server (HostCollector) and each project's resources (ProjectCollector: systemd
# units through their cgroup + `systemctl show`, folder sizes, PostgreSQL databases) every `[metrics] interval`
# seconds and drops the snapshots in each project's MetricsSource inbox. The main loop also feeds nginx access lines
# of the project's `nginx_combined` sources into per-minute request counters (NginxStats). MetricsSource.poll() ->
# MetricsSink: one gzip JSON POST per poll to `<warden>/agent/v1/metrics`, through its own Shipper (smaller queue and
# spool than logs, oldest samples dropped first).


def _read_text(path: str, limit: int = 1 << 20) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _num(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _rate(new, old, seconds: float) -> float | None:
    """Per-second rate of a counter; None without a previous value or after a counter reset."""
    if new is None or old is None or seconds <= 0 or new < old:
        return None
    return (new - old) / seconds


def _round(value, digits: int = 2):
    return None if value is None else round(value, digits)


def _unescape_mount(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile of sorted values."""
    index = max(0, min(len(values) - 1, int(-(-pct * len(values) // 100)) - 1))
    return round(values[index], 1)


class HostCollector:
    """Whole-server metrics from /proc (and statvfs of each real mount). Rates (CPU %, bytes/s) need two samples:
    the first call primes the counters and returns them as None."""

    def __init__(self, mcfg: MetricsConfig):
        self.cfg = mcfg
        self.root = mcfg.root
        self.prev_cpu: tuple[float, list[int]] | None = None
        self.prev_disks: tuple[float, dict] | None = None
        self.prev_net: tuple[float, dict] | None = None

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def cpu_count(self) -> int:
        text = _read_text(self.path("proc", "stat")) or ""
        return sum(1 for line in text.splitlines() if re.match(r"cpu\d+ ", line)) or os.cpu_count() or 1

    def meminfo(self) -> dict[str, int]:
        out = {}
        for line in (_read_text(self.path("proc", "meminfo")) or "").splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                factor = 1024 if len(parts) > 1 and parts[1].lower() == "kb" else 1
                out[key.strip()] = int(parts[0]) * factor
        return out

    def uptime(self) -> float | None:
        text = _read_text(self.path("proc", "uptime")) or ""
        try:
            return float(text.split()[0])
        except (ValueError, IndexError):
            return None

    def info(self) -> dict:
        """Static facts sent with every metrics payload."""
        release = {}
        for line in (_read_text(self.path("etc", "os-release")) or "").splitlines():
            key, _, value = line.partition("=")
            release[key.strip()] = value.strip().strip('"')
        uptime = self.uptime()
        return {
            "hostname": socket.gethostname()[:200],
            "os": (release.get("PRETTY_NAME") or "")[:200],
            "kernel": (_read_text(self.path("proc", "sys", "kernel", "osrelease")) or "").strip()[:200],
            "cpuCount": self.cpu_count(),
            "memTotal": self.meminfo().get("MemTotal"),
            "bootTime": round(time.time() - uptime) if uptime is not None else None,
        }

    def _cpu(self, now: float, lines: list[str]) -> tuple[dict | None, int | None, int | None]:
        fields, running, blocked = None, None, None
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "cpu":
                fields = [_num(v) or 0 for v in parts[1:9]]
            elif parts[0] == "procs_running" and len(parts) > 1:
                running = _num(parts[1])
            elif parts[0] == "procs_blocked" and len(parts) > 1:
                blocked = _num(parts[1])
        if not fields or len(fields) < 4:
            return None, running, blocked
        fields = (fields + [0] * 8)[:8]  # user nice system idle iowait irq softirq steal
        prev, self.prev_cpu = self.prev_cpu, (now, fields)
        if prev is None:
            return None, running, blocked
        delta = [a - b for a, b in zip(fields, prev[1], strict=True)]
        total = sum(delta)
        if total <= 0 or min(delta) < 0:
            return None, running, blocked
        user, nice, system, idle, iowait, irq, softirq, steal = delta

        def pct(value: int) -> float:
            return round(100.0 * value / total, 2)

        cpu = {
            "percent": pct(total - idle - iowait),
            "user": pct(user + nice),
            "system": pct(system + irq + softirq),
            "iowait": pct(iowait),
            "steal": pct(steal),
        }
        return cpu, running, blocked

    def _usage(self, mount: str) -> dict | None:
        target = mount if self.root in ("", "/") else self.path(mount.lstrip("/"))
        try:
            if hasattr(os, "statvfs"):
                st = os.statvfs(target)
                total, free, avail = st.f_blocks * st.f_frsize, st.f_bfree * st.f_frsize, st.f_bavail * st.f_frsize
                inodes = round(100.0 * (st.f_files - st.f_ffree) / st.f_files, 2) if st.f_files else None
            else:  # Windows (development only)
                usage = shutil.disk_usage(target)
                total, free, avail, inodes = usage.total, usage.free, usage.free, None
        except OSError:
            return None
        if total <= 0:
            return None
        used = total - free
        percent = round(100.0 * used / (used + avail), 2) if used + avail > 0 else 0.0
        return {"total": total, "used": used, "free": avail, "usedPercent": percent, "inodesUsedPercent": inodes}

    def mounts(self) -> list[dict]:
        """Real file systems (device-backed or network), one entry per device (bind mounts skipped)."""
        text = _read_text(self.path("proc", "mounts")) or _read_text(self.path("proc", "self", "mounts")) or ""
        skip = set(self.cfg.exclude_fs)
        seen: set[str] = set()
        out = []
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            device, mount, fstype = _unescape_mount(parts[0]), _unescape_mount(parts[1]), parts[2]
            if fstype in skip or device in seen:
                continue
            if not device.startswith("/") and fstype not in NETWORK_FS:
                continue
            usage = self._usage(mount)
            if usage is None:
                continue
            seen.add(device)
            out.append({"mount": mount[:200], "fstype": fstype[:32], **usage})
            if len(out) >= MAX_MOUNTS:
                break
        return out

    def disks(self, now: float) -> list[dict]:
        """Whole block devices (not partitions) from /proc/diskstats: bytes/s and busy %."""
        text = _read_text(self.path("proc", "diskstats")) or ""
        block = self.path("sys", "block")
        try:
            whole = set(os.listdir(block))
        except OSError:
            whole = None
        current = {}
        for line in text.splitlines():
            p = line.split()
            if len(p) < 14:
                continue
            name = p[2]
            if name.startswith(("loop", "ram", "zram", "sr", "fd", "nbd")) or (whole is not None and name not in whole):
                continue
            values = [_num(p[5]), _num(p[9]), _num(p[12])]
            if None not in values:
                current[name] = (values[0] * 512, values[1] * 512, values[2])
        prev, self.prev_disks = self.prev_disks, (now, current)
        out = []
        for name, (read, written, busy_ms) in sorted(current.items())[:MAX_DISKS]:
            entry = {"device": name, "readBps": None, "writeBps": None, "util": None}
            old = prev[1].get(name) if prev else None
            if old is not None:
                seconds = now - prev[0]
                entry["readBps"] = _round(_rate(read, old[0], seconds), 1)
                entry["writeBps"] = _round(_rate(written, old[1], seconds), 1)
                busy = _rate(busy_ms, old[2], seconds)  # ms busy per second
                entry["util"] = None if busy is None else round(min(100.0, busy / 10.0), 2)
            out.append(entry)
        return out

    def net(self, now: float) -> list[dict]:
        text = _read_text(self.path("proc", "net", "dev")) or ""
        current = {}
        for line in text.splitlines()[2:]:
            name, _, rest = line.partition(":")
            name, p = name.strip(), rest.split()
            if not name or len(p) < 12 or name == "lo" or name.startswith("veth"):
                continue
            values = [_num(p[i]) for i in (0, 2, 3, 8, 10, 11)]
            if None in values:
                continue
            rx, rx_err, rx_drop, tx, tx_err, tx_drop = values
            current[name] = (rx, tx, rx_err + tx_err, rx_drop + tx_drop)
        prev, self.prev_net = self.prev_net, (now, current)
        out = []
        for name, (rx, tx, errors, drops) in sorted(current.items())[:MAX_IFACES]:
            entry = {"iface": name[:64], "rxBps": None, "txBps": None, "errors": None, "drops": None}
            old = prev[1].get(name) if prev else None
            if old is not None:
                seconds = now - prev[0]
                entry["rxBps"] = _round(_rate(rx, old[0], seconds), 1)
                entry["txBps"] = _round(_rate(tx, old[1], seconds), 1)
                entry["errors"] = errors - old[2] if errors >= old[2] else None
                entry["drops"] = drops - old[3] if drops >= old[3] else None
            out.append(entry)
        return out

    def sample(self, now: float, wall: float) -> dict:
        cpu, running, blocked = self._cpu(now, (_read_text(self.path("proc", "stat")) or "").splitlines())
        mem = self.meminfo()
        memory = None
        if mem.get("MemTotal"):
            total = mem["MemTotal"]
            available = mem.get("MemAvailable", mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0))
            swap_total = mem.get("SwapTotal", 0)
            swap_used = max(0, swap_total - mem.get("SwapFree", 0))
            memory = {
                "total": total,
                "available": available,
                "used": total - available,
                "usedPercent": round(100.0 * (total - available) / total, 2),
                "swapTotal": swap_total,
                "swapUsed": swap_used,
                "swapUsedPercent": round(100.0 * swap_used / swap_total, 2) if swap_total else 0.0,
            }
        load = None
        parts = (_read_text(self.path("proc", "loadavg")) or "").split()
        try:
            load = [float(v) for v in parts[:3]] if len(parts) >= 3 else None
        except ValueError:
            load = None
        try:
            with os.scandir(self.path("proc")) as entries:
                processes = sum(1 for e in entries if e.name.isdigit())
        except OSError:
            processes = None
        fds = None
        file_nr = [_num(v) for v in (_read_text(self.path("proc", "sys", "fs", "file-nr")) or "").split()]
        if len(file_nr) >= 3 and None not in file_nr[:3]:
            used = file_nr[0] - file_nr[1]
            fds = {
                "used": used,
                "max": file_nr[2],
                "usedPercent": round(100.0 * used / file_nr[2], 4) if file_nr[2] else None,
            }
        return {
            "kind": "host",
            "ts": round(wall, 3),
            "cpu": cpu,
            "cpuCount": self.cpu_count(),
            "load": load,
            "memory": memory,
            "mounts": self.mounts(),
            "disks": self.disks(now),
            "net": self.net(now),
            "uptime": _round(self.uptime(), 0),
            "processes": {"total": processes, "running": running, "blocked": blocked},
            "fds": fds,
        }


class CgroupReader:
    """Resource usage of systemd units: cgroup v2 (`/sys/fs/cgroup/system.slice/<unit>/`), or the v1 controllers."""

    def __init__(self, root: str):
        self.base = os.path.join(root, "sys", "fs", "cgroup")
        self.v2 = os.path.exists(os.path.join(self.base, "cgroup.controllers"))

    @property
    def available(self) -> bool:
        return os.path.isdir(self.slice_dir())

    def slice_dir(self, controller: str = "") -> str:
        if self.v2:
            return os.path.join(self.base, "system.slice")
        return os.path.join(self.base, controller or "systemd", "system.slice")

    def expand(self, units: list[str]) -> list[str]:
        """Unit names; patterns (`tienda-*`) are matched against the units that have a cgroup (i.e. running)."""
        names: list[str] = []
        listing = None
        for unit in units:
            if any(c in unit for c in "*?["):
                if listing is None:
                    try:
                        listing = sorted(os.listdir(self.slice_dir()))
                    except OSError:
                        listing = []
                names += [n for n in listing if fnmatch.fnmatchcase(n, unit) and n.endswith(".service")]
            else:
                names.append(unit if "." in unit else f"{unit}.service")
        return list(dict.fromkeys(names))[:MAX_UNITS]

    def read(self, unit: str) -> dict | None:
        if self.v2:
            directory = os.path.join(self.slice_dir(), unit)
            if not os.path.isdir(directory):
                return None
            cpu_usec = None
            for line in (_read_text(os.path.join(directory, "cpu.stat")) or "").splitlines():
                key, _, value = line.partition(" ")
                if key == "usage_usec":
                    cpu_usec = _num(value)
            io_read = io_write = None
            for line in (_read_text(os.path.join(directory, "io.stat")) or "").splitlines():
                for token in line.split()[1:]:
                    key, _, value = token.partition("=")
                    if key == "rbytes":
                        io_read = (io_read or 0) + (_num(value) or 0)
                    elif key == "wbytes":
                        io_write = (io_write or 0) + (_num(value) or 0)

            def number(name: str) -> int | None:
                return _num(_read_text(os.path.join(directory, name)))

            return {
                "cpuUsec": cpu_usec,
                "memory": number("memory.current"),
                "memoryPeak": number("memory.peak"),
                "ioRead": io_read,
                "ioWrite": io_write,
                "pids": number("pids.current"),
            }
        usage = _num(_read_text(os.path.join(self.slice_dir("cpuacct"), unit, "cpuacct.usage")))
        memory = _num(_read_text(os.path.join(self.slice_dir("memory"), unit, "memory.usage_in_bytes")))
        if usage is None and memory is None:
            return None
        return {
            "cpuUsec": usage // 1000 if usage is not None else None,
            "memory": memory,
            "memoryPeak": _num(_read_text(os.path.join(self.slice_dir("memory"), unit, "memory.max_usage_in_bytes"))),
            "ioRead": None,
            "ioWrite": None,
            "pids": _num(_read_text(os.path.join(self.slice_dir("pids"), unit, "pids.current"))),
        }


UNIT_PROPERTIES = "Id,LoadState,ActiveState,SubState,NRestarts,ExecMainStartTimestampMonotonic"


def unit_states(systemctl: list[str], units: list[str], timeout: float = 10.0) -> tuple[dict[str, dict], str | None]:
    """`systemctl show` of the units: {unit: {LoadState, ActiveState, ...}} and an error message (or None)."""
    if not units:
        return {}, None
    cmd = list(systemctl) + ["show", "--no-pager", f"--property={UNIT_PROPERTIES}", "--", *units]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"no se pudo ejecutar systemctl: {exc}"
    if result.returncode != 0 and not result.stdout.strip():
        return {}, f"systemctl falló: {result.stderr.decode('utf-8', 'replace').strip()[:200] or result.returncode}"
    states: dict[str, dict] = {}
    for block in result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("Id"):
            states[props["Id"]] = props
    # `show` prints the blocks in argument order; an alias resolves to another Id: map by position too.
    blocks = list(states.values())
    if len(blocks) == len(units):
        for unit, props in zip(units, blocks, strict=True):
            states.setdefault(unit, props)
    return states, None


def disk_usage(path: str, max_entries: int, max_seconds: float) -> dict:
    """Bytes used under `path` (allocated blocks; never follows symlinks), bounded in entries and time."""
    started = time.monotonic()
    total = files = entries = 0
    partial = False
    try:
        os.stat(path, follow_symlinks=False)
    except OSError as exc:
        return {"path": path, "bytes": None, "files": None, "partial": True, "error": exc.strerror or str(exc)}
    stack = [path]
    while stack and not partial:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    entries += 1
                    if entries > max_entries or time.monotonic() - started > max_seconds:
                        partial = True
                        break
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    blocks = getattr(st, "st_blocks", None)
                    total += blocks * 512 if blocks is not None else st.st_size
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        files += 1
        except OSError:
            partial = True  # unreadable folder: the total is a lower bound
            continue
    return {
        "path": path,
        "bytes": total,
        "files": files,
        "partial": partial,
        "seconds": round(time.monotonic() - started, 2),
    }


def postgres_stats(psql: list[str], names: list[str], timeout: float = 15.0) -> tuple[dict[str, dict], str | None]:
    """Size, connections and counters of PostgreSQL databases through `psql` (no driver needed)."""
    if not names:
        return {}, None
    quoted = ", ".join("'" + n.replace("'", "''") + "'" for n in names)
    sql = (
        "SELECT d.datname, pg_database_size(d.oid), s.numbackends, s.xact_commit, s.xact_rollback, s.deadlocks "
        f"FROM pg_database d JOIN pg_stat_database s ON s.datid = d.oid WHERE d.datname IN ({quoted})"
    )
    cmd = list(psql) + ["-X", "-A", "-t", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PGCONNECT_TIMEOUT": "5", "PGAPPNAME": "warden-agent"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"no se pudo ejecutar psql: {exc}"
    if result.returncode != 0:
        return {}, f"psql falló: {result.stderr.decode('utf-8', 'replace').strip()[:200] or result.returncode}"
    out = {}
    for line in result.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) == 6:
            out[parts[0]] = {
                "size": _num(parts[1]),
                "connections": _num(parts[2]),
                "commits": _num(parts[3]),
                "rollbacks": _num(parts[4]),
                "deadlocks": _num(parts[5]),
            }
    return out, None


class ProjectCollector:
    """One project's resources: its systemd units, folders and databases."""

    def __init__(self, project: ProjectConfig, mcfg: MetricsConfig, cgroup: CgroupReader):
        self.project, self.cfg, self.cgroup = project, mcfg, cgroup
        self.pm = project.metrics
        self.prev_units: dict[str, tuple[float, dict]] = {}
        self.prev_db: dict[str, tuple[float, dict]] = {}
        self.du: dict[str, dict] = {}
        self.du_next = 0.0

    def units(self) -> list[str]:
        return self.cgroup.expand(self.pm.units)

    def sample(self, now: float, wall: float, states: dict, uptime, cpu_count: int, databases: dict) -> dict:
        units = []
        for name in self.units():
            state = states.get(name, {})
            usage = self.cgroup.read(name)
            entry = {
                "name": name,
                "load": state.get("LoadState"),
                "active": state.get("ActiveState"),
                "sub": state.get("SubState"),
                "restarts": _num(state.get("NRestarts")),
                "startedAt": None,
            }
            mono = _num(state.get("ExecMainStartTimestampMonotonic"))
            if mono and uptime is not None:
                entry["startedAt"] = round(wall - uptime + mono / 1e6)
            if usage is not None:
                prev = self.prev_units.get(name)
                seconds = now - prev[0] if prev else 0
                cores = _rate(usage["cpuUsec"], prev[1]["cpuUsec"], seconds) if prev else None
                cores = cores / 1e6 if cores is not None else None
                entry.update(
                    {
                        "cpu": round(100.0 * cores / cpu_count, 2) if cores is not None else None,
                        "cpuCores": _round(cores, 4),
                        "memory": usage["memory"],
                        "memoryPeak": usage["memoryPeak"],
                        "ioReadBps": _round(_rate(usage["ioRead"], prev[1]["ioRead"], seconds), 1) if prev else None,
                        "ioWriteBps": _round(_rate(usage["ioWrite"], prev[1]["ioWrite"], seconds), 1) if prev else None,
                        "pids": usage["pids"],
                    }
                )
                self.prev_units[name] = (now, usage)
            units.append(entry)
        if self.pm.paths and now >= self.du_next:
            self.du_next = now + self.cfg.du_interval
            for path in self.pm.paths:
                self.du[path] = {
                    **disk_usage(path, self.cfg.du_max_entries, self.cfg.du_max_seconds),
                    "at": round(wall),
                }
        dbs = []
        for name in self.pm.databases:
            stats = databases.get(name)
            if stats is None:
                continue
            prev = self.prev_db.get(name)
            seconds = now - prev[0] if prev else 0
            entry = {"name": name, "size": stats["size"], "connections": stats["connections"]}
            entry["commitsPerSec"] = _round(_rate(stats["commits"], prev[1]["commits"], seconds), 2) if prev else None
            entry["rollbacksPerSec"] = (
                _round(_rate(stats["rollbacks"], prev[1]["rollbacks"], seconds), 2) if prev else None
            )
            new_deadlocks = None
            if prev and stats["deadlocks"] is not None and prev[1]["deadlocks"] is not None:
                new_deadlocks = max(0, stats["deadlocks"] - prev[1]["deadlocks"])
            entry["deadlocks"] = new_deadlocks
            self.prev_db[name] = (now, stats)
            dbs.append(entry)
        return {
            "kind": "project",
            "ts": round(wall, 3),
            "units": units,
            "paths": [self.du[p] for p in self.pm.paths if p in self.du],
            "databases": dbs,
        }


class NginxStats:
    """Per-minute request counters of a vhost, fed with the access lines the agent already reads.

    Minutes come from nginx's `$time_local`; lines older than 15 minutes (a backlog read with `from_beginning`) are
    not counted. A minute is sent once it is over (plus 5 s for late lines); latency percentiles need `$request_time`
    in the log format (see agent/README.md)."""

    MAX_AGE = 900
    MAX_BUCKETS = 20

    def __init__(self, vhost: str):
        self.vhost = vhost
        self.lock = threading.Lock()
        self.buckets: dict[int, dict] = {}
        self.random = random.Random()

    def observe(self, meta: dict, ts: float | None, wall: float) -> None:
        status = _num(meta.get("status"))
        if status is None:
            return
        when = wall if ts is None or ts > wall + 120 else ts
        if when < wall - self.MAX_AGE:
            return
        minute = int(when // 60 * 60)
        ms = None
        if meta.get("request_time") is not None:
            try:
                ms = float(meta["request_time"]) * 1000.0
            except ValueError:
                ms = None
        with self.lock:
            bucket = self.buckets.get(minute)
            if bucket is None:
                if len(self.buckets) >= self.MAX_BUCKETS:
                    return
                bucket = self.buckets[minute] = {
                    "requests": 0,
                    "status": {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0},
                    "bytes": 0,
                    "times": [],
                    "timed": 0,
                    "max": 0.0,
                }
            bucket["requests"] += 1
            klass = f"{status // 100}xx"
            if klass in bucket["status"]:
                bucket["status"][klass] += 1
            bucket["bytes"] += _num(meta.get("bytes")) or 0
            if ms is not None:
                bucket["timed"] += 1
                bucket["max"] = max(bucket["max"], ms)
                if len(bucket["times"]) < MAX_NGINX_TIMES:
                    bucket["times"].append(ms)
                else:  # reservoir sampling keeps the percentiles unbiased under heavy traffic
                    slot = self.random.randrange(bucket["timed"])
                    if slot < MAX_NGINX_TIMES:
                        bucket["times"][slot] = ms

    def drain(self, wall: float, force: bool = False) -> list[dict]:
        with self.lock:
            ready = sorted(m for m in self.buckets if force or m + 65 <= wall)
            buckets = [(m, self.buckets.pop(m)) for m in ready]
        out = []
        for minute, bucket in buckets:
            sample = {
                "kind": "nginx",
                "ts": minute,
                "vhost": self.vhost,
                "requests": bucket["requests"],
                "status": bucket["status"],
                "bytes": bucket["bytes"],
            }
            if bucket["times"]:
                times = sorted(bucket["times"])
                sample["latency"] = {
                    "p50": _percentile(times, 50),
                    "p95": _percentile(times, 95),
                    "max": round(bucket["max"], 1),
                }
            out.append(sample)
        return out


class MetricsSource:
    """Metrics of one project: snapshots dropped in `inbox` by the collector thread, plus nginx minute counters."""

    kind = "metrics"

    def __init__(self, project: ProjectConfig, reports_host: bool):
        self.project = project
        self.reports_host = reports_host
        self.inbox: collections.deque[dict] = collections.deque(maxlen=200)
        self.nginx_sources = {s.name for s in project.sources if s.type == "file" and s.parser == "nginx_combined"}
        vhost = (project.metrics.nginx_vhost if project.metrics else None) or project.name
        self.nginx = NginxStats(vhost) if self.nginx_sources else None

    def observe(self, source: Source, record: Record, wall: float) -> None:
        if self.nginx is not None and record.line is not None and source.cfg.name in self.nginx_sources:
            self.nginx.observe(record.meta, nginx_time(record.line), wall)

    def poll(self, wall: float, force: bool = False) -> list[dict]:
        out = []
        while self.inbox:
            out.append(self.inbox.popleft())
        if self.nginx is not None:
            out.extend(self.nginx.drain(wall, force))
        return out


class MetricsSink:
    """Sends the samples of one poll in one request; its own Shipper (queue, spool and endpoint for metrics)."""

    def __init__(self, project: ProjectConfig, cfg: AgentConfig, stats: Stats, once: bool):
        m = cfg.metrics
        self.stats = stats
        self.tracker = CommitTracker(lambda _positions: None)
        self.shipper = Shipper(
            project,
            cfg,
            self.tracker,
            stats,
            once,
            url=project.metrics_url,
            spool=m.spool,
            spool_dir=os.path.join(cfg.state_dir, "spool-metrics", project.name),
            spool_max=m.spool_max_bytes,
            queue_max=m.queue_max_bytes,
            noun="muestras",
            drop_oldest=True,
        )

    def send(self, samples: list[dict], host: dict) -> None:
        if not samples:
            return
        self.stats.add("read", len(samples))
        if time.monotonic() < self.shipper.unsupported_until:
            self.stats.add("dropped", len(samples))
            return
        body = {"agent": {"name": "warden-agent", "version": __version__}, "host": host, "samples": samples}
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.shipper.submit(Batch(self.tracker.new_seq(), gzip.compress(raw, compresslevel=6), len(samples), {}))


class MetricsCollector:
    """The thread that measures the server and the projects every `[metrics] interval` seconds."""

    def __init__(self, cfg: AgentConfig, sources: list[MetricsSource]):
        self.cfg = cfg
        self.m = cfg.metrics
        self.host = HostCollector(self.m)
        self.cgroup = CgroupReader(self.m.root)
        self.sources = sources
        self.host_source = next((s for s in sources if s.reports_host), None) if self.m.host else None
        self.projects = {
            s.project.name: ProjectCollector(s.project, self.m, self.cgroup)
            for s in sources
            if s.project.metrics is not None and s.project.metrics.enabled
        }
        self.info = self.host.info()
        self.info_at = time.monotonic()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="metrics", daemon=True)
        self._warned: set = set()

    def host_block(self) -> dict:
        labels = dict(self.cfg.labels)
        name = self.m.host_name or labels.pop("host", None) or self.info["hostname"] or "servidor"
        labels.pop("host", None)
        return {**self.info, "name": name[:100], "labels": labels, "agentVersion": __version__}

    def warn_once(self, key, message: str, *args) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message, *args)

    def collect(self, send: bool = True) -> None:
        now, wall = time.monotonic(), time.time()
        if now - self.info_at > 600:
            self.info, self.info_at = self.host.info(), now
        host = self.host.sample(now, wall) if self.host_source is not None else None
        uptime, cpu_count = self.host.uptime(), self.host.cpu_count()
        units = list(dict.fromkeys(u for c in self.projects.values() for u in c.units()))
        states, error = unit_states(self.m.systemctl, units)
        if error:
            self.warn_once(("systemctl", error), "métricas: %s (sin estado de los servicios)", error)
        databases: dict = {}
        names = sorted({d for c in self.projects.values() for d in c.pm.databases})
        if self.m.postgres and names:
            databases, error = postgres_stats(self.m.psql, names)
            if error:
                self.warn_once(("psql", error), "métricas: %s (sin métricas de PostgreSQL)", error)
        samples = {name: c.sample(now, wall, states, uptime, cpu_count, databases) for name, c in self.projects.items()}
        if not send:
            return
        if host is not None:
            self.host_source.inbox.append(host)
        for source in self.sources:
            sample = samples.get(source.project.name)
            if sample is not None and (sample["units"] or sample["paths"] or sample["databases"]):
                source.inbox.append(sample)

    def collect_once(self) -> None:
        """`--once`: prime the counters, wait a second and measure (rates need two readings)."""
        self.collect(send=False)
        time.sleep(1.0)
        self.collect()

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(15)

    def _run(self) -> None:
        try:
            self.collect(send=False)  # first reading only primes the counters
        except Exception:
            log.exception("métricas: error al medir")
        next_at = time.monotonic() + self.m.interval
        while not self.stop_event.wait(max(0.0, next_at - time.monotonic())):
            try:
                self.collect()
            except Exception:
                log.exception("métricas: error al medir")
            next_at += self.m.interval
            if next_at < time.monotonic():
                next_at = time.monotonic() + self.m.interval


# --- agent ------------------------------------------------------------------------------------------------


class Pipeline:
    def __init__(
        self,
        project: ProjectConfig,
        cfg: AgentConfig,
        state: State,
        once: bool,
        secrets: list[str],
        reports_host: bool = False,
    ):
        self.project = project
        self.stats = Stats()
        self.tracker = CommitTracker(state.apply)
        self.sink = LokiSink(project, cfg, self.tracker, self.stats, once)
        self.sources: list[Source] = []
        for source_cfg in project.sources:
            labels = {**project.labels, **source_cfg.labels}
            labels.setdefault("source", source_cfg.name)
            sid = f"{project.name}/{source_cfg.name}"
            processor = Processor(source_cfg, secrets)
            self.sources.append(SOURCE_TYPES[source_cfg.type](sid, source_cfg, labels, processor, state, cfg))
        self.metrics: MetricsSource | None = None
        self.metrics_sink: MetricsSink | None = None
        self.metrics_stats = Stats()
        if cfg.metrics.enabled and project.metrics is not None and project.metrics.enabled:
            self.metrics = MetricsSource(project, reports_host)
            self.metrics_sink = MetricsSink(project, cfg, self.metrics_stats, once)

    def shippers(self) -> list[Shipper]:
        return [self.sink.shipper] + ([self.metrics_sink.shipper] if self.metrics_sink is not None else [])


class _Lock:
    """Exclusive lock on the state directory (two agents on the same state would duplicate and lose lines)."""

    def __init__(self, directory: str):
        self.path = os.path.join(directory, "agent.lock")
        self.fh = None

    def acquire(self) -> bool:
        self.fh = open(self.path, "a+")  # noqa: SIM115
        try:
            import fcntl
        except ImportError:  # Windows (development only)
            return True
        try:
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def release(self) -> None:
        if self.fh is not None:
            self.fh.close()


class Agent:
    def __init__(self, cfg: AgentConfig, once: bool = False):
        self.cfg, self.once = cfg, once
        self.stop_event = threading.Event()
        self.pipelines: list[Pipeline] = []
        self.state: State | None = None
        self.collector: MetricsCollector | None = None

    def request_stop(self, *_args) -> None:
        self.stop_event.set()

    def _stats_line(self, pipeline: Pipeline) -> str:
        s = pipeline.stats.snapshot()
        queued, spooled = pipeline.sink.shipper.pending()
        line = (
            f"[{pipeline.project.name}] leídas={s['read']} enviadas={s['sent']} pendientes={queued} "
            f"spool={spooled // 1024} KB reintentos={s['retries']} rechazadas={s['rejected']} "
            f"descartadas={s['dropped']}"
        )
        if pipeline.metrics_sink is not None:
            m = pipeline.metrics_stats.snapshot()
            line += f" | métricas: enviadas={m['sent']} rechazadas={m['rejected']} descartadas={m['dropped']}"
        return line

    def _host_pipeline(self) -> str | None:
        """Name of the project that carries the server metrics (`host_project`, else the first with metrics)."""
        m = self.cfg.metrics
        if not (m.enabled and m.host):
            return None
        with_metrics = [p.name for p in self.cfg.projects if p.metrics is not None and p.metrics.enabled]
        if m.host_project is not None:
            return m.host_project if m.host_project in with_metrics else None
        return with_metrics[0] if with_metrics else None

    def _send_metrics(self, pipeline: Pipeline, wall: float, force: bool = False) -> None:
        if pipeline.metrics is None or self.collector is None:
            return
        samples = pipeline.metrics.poll(wall, force)
        if samples:
            pipeline.metrics_sink.send(samples, self.collector.host_block())

    def run(self) -> int:
        cfg = self.cfg
        try:
            os.makedirs(cfg.state_dir, mode=0o700, exist_ok=True)
        except OSError as exc:
            log.error("No se pudo crear el directorio de estado %s: %s", cfg.state_dir, exc)
            return 1
        lock = _Lock(cfg.state_dir)
        try:
            if not lock.acquire():
                log.error("Otro warden-agent ya usa %s", cfg.state_dir)
                return 1
        except OSError as exc:
            log.error("No se pudo escribir en %s: %s", cfg.state_dir, exc)
            return 1
        try:
            return self._run()
        finally:
            lock.release()

    def _run(self) -> int:
        cfg = self.cfg
        self.state = State(os.path.join(cfg.state_dir, "state.json"))
        secrets = [p.public_key for p in cfg.projects]
        host_pipeline = self._host_pipeline()
        self.pipelines = [
            Pipeline(p, cfg, self.state, self.once, secrets, reports_host=p.name == host_pipeline) for p in cfg.projects
        ]
        for pipeline in self.pipelines:
            for shipper in pipeline.shippers():
                shipper.start()
            for source in pipeline.sources:
                source.start(self.once)
        metric_sources = [p.metrics for p in self.pipelines if p.metrics is not None]
        if metric_sources:
            self.collector = MetricsCollector(cfg, metric_sources)
            if self.once:
                self.collector.collect_once()
            else:
                self.collector.start()
        log.info(
            "warden-agent %s: %d proyecto(s), %d fuente(s), métricas %s%s",
            __version__,
            len(self.pipelines),
            sum(len(p.sources) for p in self.pipelines),
            f"cada {cfg.metrics.interval:g} s (servidor vía {host_pipeline or '-'})"
            if metric_sources
            else "desactivadas",
            " (--once)" if self.once else "",
        )
        last_save = last_stats = time.monotonic()
        keep = {s.sid: set() for p in self.pipelines for s in p.sources}
        while not self.stop_event.is_set():
            now = time.monotonic()
            wall = time.time()
            busy = False
            finished = True
            for pipeline in self.pipelines:
                self._send_metrics(pipeline, wall)
                if pipeline.sink.full():
                    finished = False  # backpressure: the files / journal keep the lines meanwhile
                    continue
                for source in pipeline.sources:
                    try:
                        records, more = source.poll(now)
                    except Exception:
                        log.exception("%s: error leyendo la fuente", source.sid)
                        records, more = [], False
                    busy = busy or more
                    finished = finished and source.exhausted()
                    lines = 0
                    for record in records:
                        lines += record.line is not None
                        if pipeline.metrics is not None:
                            pipeline.metrics.observe(source, record, wall)
                        pipeline.sink.add(record, now)
                    if lines:
                        pipeline.stats.add("read", lines)
                pipeline.sink.tick(now)
            if self.once and finished and not busy:
                break
            if now - last_save >= 1.0:
                for pipeline in self.pipelines:
                    for source in pipeline.sources:
                        keep[source.sid] = source.keep_state()
                self.state.prune(keep)
                self.state.save()
                last_save = now
            if now - last_stats >= cfg.stats_interval:
                for pipeline in self.pipelines:
                    log.info("%s", self._stats_line(pipeline))
                last_stats = now
            if not busy:
                self.stop_event.wait(cfg.poll_interval)
        return self._shutdown()

    def _shutdown(self) -> int:
        now = time.monotonic()
        if self.collector is not None:
            self.collector.stop()
        for pipeline in self.pipelines:
            if self.once:
                for source in pipeline.sources:
                    for record in source.finish(now):
                        if record.line is not None:
                            pipeline.stats.add("read")
                        if pipeline.metrics is not None:
                            pipeline.metrics.observe(source, record, time.time())
                        pipeline.sink.add(record, now)
            # Pending multiline records are not flushed on a service stop: they are read again on restart.
            pipeline.sink.flush()
            # The current minute of request counters goes out partial; Warden adds up a minute sent twice.
            self._send_metrics(pipeline, time.time(), force=True)
        timeout = float("inf") if self.once else self.cfg.shutdown_timeout
        for pipeline in self.pipelines:
            for shipper in pipeline.shippers():
                shipper.stop(timeout)
        for pipeline in self.pipelines:
            for shipper in pipeline.shippers():
                shipper.join(None if self.once else self.cfg.shutdown_timeout + self.cfg.timeout + 1)
        for pipeline in self.pipelines:
            for source in pipeline.sources:
                source.stop()
        self.state.save(force=True)
        failed = False
        for pipeline in self.pipelines:
            log.info("%s", self._stats_line(pipeline))
            failed = failed or any(shipper.failed for shipper in pipeline.shippers())
        # A service stop with unsent lines is not an error (they are spooled or read again on restart).
        return 1 if failed and self.once else 0


# --- --check ----------------------------------------------------------------------------------------------


def _mask(key: str) -> str:
    return f"{key[:4]}…{key[-2:]}" if len(key) > 8 else "…"


def check(cfg: AgentConfig, out=None) -> int:
    """Validate the configuration, test each project's key against Warden and look at the sources."""
    out = out or sys.stdout
    ok = True

    def say(text: str) -> None:
        print(text, file=out, flush=True)

    sources = sum(len(p.sources) for p in cfg.projects)
    say(f"OK     configuración válida: {len(cfg.projects)} proyecto(s), {sources} fuente(s) ({cfg.path or '-'})")
    if cfg.path and os.name == "posix":
        try:
            mode = os.stat(cfg.path).st_mode
            if mode & 0o077:
                say(f"AVISO  {cfg.path} contiene claves y otros usuarios pueden leerlo: chmod 600 {cfg.path}")
        except OSError:
            pass
    probe = os.path.join(cfg.state_dir, ".check")
    try:
        os.makedirs(cfg.state_dir, mode=0o700, exist_ok=True)
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
        say(f"OK     directorio de estado {cfg.state_dir} con escritura")
    except OSError as exc:
        ok = False
        say(f"ERROR  no se puede escribir en el directorio de estado {cfg.state_dir}: {exc}")
    empty = gzip.compress(b'{"streams":[]}')
    for project in cfg.projects:
        who = f"proyecto {project.name!r} (id {project.project_id}, clave {_mask(project.public_key)})"
        response = WardenClient(project, cfg.timeout).push(empty)
        status = response.status
        if status is not None and 200 <= status < 300:
            say(f"OK     {who}: Warden aceptó la clave en {project.push_url}")
        else:
            ok = False
            if status is None:
                reason = f"no se pudo conectar con {project.url}: {response.detail}"
            elif status == 401:
                reason = "clave pública inválida o inactiva (401). Cópiala de Enviar logs y uso."
            elif status == 404:
                reason = "proyecto no encontrado o sin acceso (404). Revisa project_id."
            elif status == 429:
                reason = "límite de envío superado (429); la clave es válida, reintenta luego."
            else:
                reason = f"HTTP {status}: {response.detail or '-'}"
            say(f"ERROR  {who}: {reason}")
        for source in project.sources:
            sid = f"{project.name}/{source.name}"
            if source.type == "file":
                matched = [
                    p
                    for pattern in source.paths
                    for p in glob.glob(pattern, recursive=True)
                    if os.path.isfile(p) and not excluded(p, source.exclude)
                ]
                if not matched:
                    say(f"AVISO  {sid}: ningún archivo coincide con {', '.join(source.paths)} (se seguirá buscando)")
                    continue
                unreadable = [p for p in matched if not os.access(p, os.R_OK)]
                if unreadable:
                    say(
                        f"AVISO  {sid}: sin permiso de lectura en {unreadable[0]}"
                        + (f" y {len(unreadable) - 1} más" if len(unreadable) > 1 else "")
                        + " (agrega el usuario del agente al grupo del archivo, p. ej. adm)"
                    )
                else:
                    say(f"OK     {sid}: {len(matched)} archivo(s) legibles")
            else:
                binary = source.journalctl[0]
                if shutil.which(binary) is None and not os.path.isfile(binary):
                    say(f"AVISO  {sid}: no se encontró {binary} (¿systemd?)")
                    continue
                cmd = list(source.journalctl) + ["--output=json", "--no-pager", "--quiet", "--lines=1"]
                cmd += [f"--unit={unit}" for unit in source.units]
                try:
                    result = subprocess.run(cmd, capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    say(f"AVISO  {sid}: no se pudo ejecutar journalctl: {exc}")
                    continue
                if result.returncode != 0:
                    detail = result.stderr.decode("utf-8", "replace").strip()[:200]
                    say(f"AVISO  {sid}: journalctl falló ({detail or result.returncode})")
                elif not result.stdout.strip():
                    say(
                        f"AVISO  {sid}: sin entradas para {', '.join(source.units)} (¿nombre de unidad correcto? "
                        "¿el usuario está en el grupo systemd-journal?)"
                    )
                else:
                    say(f"OK     {sid}: journald responde para {', '.join(source.units)}")
    ok = check_metrics(cfg, say) and ok
    say("Todo listo." if ok else "Hay errores: corrígelos antes de iniciar el servicio.")
    return 0 if ok else 1


def _size(value) -> str:
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return "-"


def check_metrics(cfg: AgentConfig, say) -> bool:
    """`--check` of the metrics: endpoint and key, each collector once. Only the endpoint can be an ERROR."""
    m = cfg.metrics
    projects = [p for p in cfg.projects if p.metrics is not None and p.metrics.enabled]
    if not m.enabled or not projects:
        say(
            "OK     métricas desactivadas ([metrics] enabled = false)"
            if not m.enabled
            else "AVISO  ningún proyecto con métricas"
        )
        return True
    ok = True
    empty = gzip.compress(b'{"samples":[]}')
    for project in projects:
        response = WardenClient(project, cfg.timeout, project.metrics_url).push(empty)
        status = response.status
        if status is not None and 200 <= status < 300:
            say(f"OK     proyecto {project.name!r}: Warden acepta métricas en {project.metrics_url}")
        elif status == 404:
            say(
                f"AVISO  proyecto {project.name!r}: Warden no recibe métricas (404); actualiza Warden. "
                "Los logs funcionan."
            )
        elif status == 401:
            ok = False
            say(f"ERROR  proyecto {project.name!r}: clave inválida para métricas (401)")
        elif status is None:
            ok = False
            say(f"ERROR  proyecto {project.name!r}: no se pudo conectar con {project.url}: {response.detail}")
        else:
            say(f"AVISO  proyecto {project.name!r}: métricas respondieron HTTP {status}: {response.detail or '-'}")
    host = HostCollector(m)
    agent = Agent(cfg)
    host_project = agent._host_pipeline()
    if host_project:
        now = time.monotonic()
        host.sample(now, time.time())
        time.sleep(0.2)
        sample = host.sample(time.monotonic(), time.time())
        if sample["memory"] is None:
            say(f"AVISO  métricas del servidor: no se pudo leer {host.path('proc', 'meminfo')}")
        else:
            name = m.host_name or cfg.labels.get("host") or socket.gethostname()
            say(
                f"OK     servidor {name!r} (vía {host_project}): {sample['cpuCount']} CPU, "
                f"RAM {_size(sample['memory']['total'])} ({sample['memory']['usedPercent']:.0f} % en uso), "
                f"{len(sample['mounts'])} disco(s) montado(s), {len(sample['disks'])} dispositivo(s), "
                f"{len(sample['net'])} interfaz(ces) de red"
            )
    else:
        say("OK     métricas del servidor desactivadas ([metrics] host = false)")
    cgroup = CgroupReader(m.root)
    for project in projects:
        pm = project.metrics
        who = f"{project.name}/métricas"
        units = cgroup.expand(pm.units)
        if pm.units and not units:
            say(f"AVISO  {who}: ninguna unidad en ejecución coincide con {', '.join(pm.units)}")
        if units:
            states, error = unit_states(m.systemctl, units)
            if error:
                say(f"AVISO  {who}: {error} (sin estado de los servicios)")
            parts = []
            for unit in units:
                state = states.get(unit, {})
                if state.get("LoadState") == "not-found":
                    parts.append(f"{unit} no existe")
                    continue
                usage = cgroup.read(unit)
                parts.append(
                    f"{unit} {state.get('ActiveState', '?')}"
                    + (f", {_size(usage['memory'])}" if usage and usage.get("memory") is not None else ", sin cgroup")
                )
            missing = [p for p in parts if p.endswith("no existe") or p.endswith("sin cgroup")]
            say(f"{'AVISO ' if missing else 'OK    '} {who}: " + "; ".join(parts))
        for path in pm.paths:
            if not os.path.isdir(path):
                say(f"AVISO  {who}: la carpeta {path} no existe")
            elif not os.access(path, os.R_OK | os.X_OK):
                say(
                    f"AVISO  {who}: sin permiso de lectura en {path} "
                    "(agrega el usuario del agente al grupo, p. ej. www-data)"
                )
            else:
                say(f"OK     {who}: {path} se mide cada {m.du_interval / 60:g} min")
        pipeline_nginx = [s.name for s in project.sources if s.type == "file" and s.parser == "nginx_combined"]
        if pipeline_nginx:
            say(
                f"OK     {who}: peticiones por minuto de {pm.nginx_vhost or project.name} ({', '.join(pipeline_nginx)})"
            )
        elif pm.nginx_vhost:
            say(f'AVISO  {who}: nginx_vhost sin una fuente con parser = "nginx_combined" (no habrá peticiones)')
        if pm.databases:
            if not m.postgres:
                say(f"AVISO  {who}: databases sin [metrics.postgres] enabled = true")
            else:
                stats, error = postgres_stats(m.psql, pm.databases)
                if error:
                    say(f"AVISO  {who}: {error}")
                for name in pm.databases:
                    if name in stats:
                        say(f"OK     {who}: base {name} ({_size(stats[name]['size'])})")
                    elif not error:
                        say(f"AVISO  {who}: la base {name} no existe")
    return ok


# --- command line -----------------------------------------------------------------------------------------


class _JournalFormatter(logging.Formatter):
    """`<N>` syslog priority prefixes when stderr goes to journald (systemd sets JOURNAL_STREAM)."""

    PRIORITIES = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4, logging.ERROR: 3, logging.CRITICAL: 2}

    def format(self, record: logging.LogRecord) -> str:
        return f"<{self.PRIORITIES.get(record.levelno, 6)}>{super().format(record)}"


def setup_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    if os.environ.get("JOURNAL_STREAM"):
        handler.setFormatter(_JournalFormatter("%(message)s"))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.handlers[:] = [handler]
    log.setLevel(level.upper())
    log.propagate = False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="warden-agent",
        description="Envía a Warden logs (archivos y journald) y métricas del servidor y de sus proyectos.",
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("WARDEN_AGENT_CONFIG", DEFAULT_CONFIG),
        help=f"archivo TOML (por defecto {DEFAULT_CONFIG})",
    )
    parser.add_argument("--once", action="store_true", help="lee lo disponible, envía una medición y termina")
    parser.add_argument("--check", action="store_true", help="valida la configuración y la clave contra Warden")
    parser.add_argument("--version", action="version", version=f"warden-agent {__version__}")
    parser.add_argument("--log-level", choices=("debug", "info", "warning", "error"), help="nivel de los mensajes")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # odd locales must not crash the agent
        except (AttributeError, ValueError):
            pass
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"ERROR  {exc}", file=sys.stderr)
        return 2
    setup_logging(args.log_level or cfg.log_level)
    if args.check:
        return check(cfg)
    agent = Agent(cfg, once=args.once)
    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), agent.request_stop)
            except ValueError:  # not the main thread
                pass
    return agent.run()


if __name__ == "__main__":
    sys.exit(main())
