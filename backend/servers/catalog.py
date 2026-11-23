"""The metrics Warden stores from warden-agent samples (`kind` host / project / nginx), and how to read them.

`agg`: `gauge` = a measured level, its minute value is the average of the samples (`sum / n`); `sum` = a count per
minute (requests, 5xx, deadlocks), its value is `sum`. `target` names the mount, device, interface, unit, vhost,
folder or database ("" for the whole host / project).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str  # percent | bytes | bytes_per_second | count | per_second | ms | seconds | load | bool
    agg: str = "gauge"
    scope: str = "host"  # host | project


METRICS: dict[str, Metric] = {
    m.key: m
    for m in [
        # Host.
        Metric("cpu.percent", "CPU en uso", "percent"),
        Metric("cpu.user", "CPU de aplicaciones", "percent"),
        Metric("cpu.system", "CPU del sistema", "percent"),
        Metric("cpu.iowait", "Espera de disco (iowait)", "percent"),
        Metric("cpu.steal", "CPU robada por el hipervisor (steal)", "percent"),
        Metric("load.1", "Carga (1 min)", "load"),
        Metric("load.5", "Carga (5 min)", "load"),
        Metric("load.15", "Carga (15 min)", "load"),
        Metric("mem.used_percent", "Memoria en uso", "percent"),
        Metric("mem.used", "Memoria usada", "bytes"),
        Metric("mem.available", "Memoria disponible", "bytes"),
        Metric("swap.used", "Swap usada", "bytes"),
        Metric("swap.used_percent", "Swap en uso", "percent"),
        Metric("disk.used_percent", "Disco en uso", "percent"),
        Metric("disk.used", "Disco usado", "bytes"),
        Metric("disk.free", "Disco libre", "bytes"),
        Metric("disk.inodes_percent", "Inodos en uso", "percent"),
        Metric("diskio.read", "Lectura de disco", "bytes_per_second"),
        Metric("diskio.write", "Escritura de disco", "bytes_per_second"),
        Metric("diskio.util", "Disco ocupado", "percent"),
        Metric("net.rx", "Red: recibido", "bytes_per_second"),
        Metric("net.tx", "Red: enviado", "bytes_per_second"),
        Metric("net.errors", "Red: errores", "count", agg="sum"),
        Metric("procs.total", "Procesos", "count"),
        Metric("procs.running", "Procesos ejecutándose", "count"),
        Metric("procs.blocked", "Procesos bloqueados", "count"),
        Metric("fds.used", "Archivos abiertos", "count"),
        # Project: systemd units (target = unit) and their sum (target "").
        Metric("unit.cpu", "CPU del servicio (% del servidor)", "percent", scope="project"),
        Metric("unit.memory", "Memoria del servicio", "bytes", scope="project"),
        Metric("unit.io_read", "Lectura de disco del servicio", "bytes_per_second", scope="project"),
        Metric("unit.io_write", "Escritura de disco del servicio", "bytes_per_second", scope="project"),
        Metric("unit.pids", "Procesos del servicio", "count", scope="project"),
        Metric("unit.up", "Servicio activo", "bool", scope="project"),
        Metric("unit.restarts", "Reinicios automáticos (systemd)", "count", scope="project"),
        Metric("project.cpu", "CPU del proyecto (% del servidor)", "percent", scope="project"),
        Metric("project.memory", "Memoria del proyecto", "bytes", scope="project"),
        # Project: nginx vhost (target = vhost).
        Metric("http.requests", "Peticiones", "count", agg="sum", scope="project"),
        Metric("http.2xx", "Respuestas 2xx", "count", agg="sum", scope="project"),
        Metric("http.3xx", "Respuestas 3xx", "count", agg="sum", scope="project"),
        Metric("http.4xx", "Respuestas 4xx", "count", agg="sum", scope="project"),
        Metric("http.5xx", "Respuestas 5xx", "count", agg="sum", scope="project"),
        Metric("http.bytes", "Bytes enviados", "bytes", agg="sum", scope="project"),
        Metric("http.p50", "Tiempo de respuesta (mediana)", "ms", scope="project"),
        Metric("http.p95", "Tiempo de respuesta (p95)", "ms", scope="project"),
        Metric("http.max", "Tiempo de respuesta (máximo)", "ms", scope="project"),
        # Project: folders and databases.
        Metric("path.bytes", "Tamaño de la carpeta", "bytes", scope="project"),
        Metric("path.files", "Archivos de la carpeta", "count", scope="project"),
        Metric("db.size", "Tamaño de la base de datos", "bytes", scope="project"),
        Metric("db.connections", "Conexiones a la base de datos", "count", scope="project"),
        Metric("db.commits", "Transacciones por segundo", "per_second", scope="project"),
        Metric("db.rollbacks", "Rollbacks por segundo", "per_second", scope="project"),
        Metric("db.deadlocks", "Deadlocks", "count", agg="sum", scope="project"),
    ]
}


def value_of(metric: str, n: int, total: float) -> float | None:
    """The point's value: average of a gauge, total of a counter."""
    spec = METRICS.get(metric)
    if spec is not None and spec.agg == "sum":
        return total
    return total / n if n else None


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return float(value)


def host_points(sample: dict) -> list[tuple[str, str, float]]:
    """(metric, target, value) of a `host` sample."""
    out: list[tuple[str, str, float]] = []

    def add(metric: str, value, target: str = "") -> None:
        number = _num(value)
        if number is not None:
            out.append((metric, target, number))

    cpu = sample.get("cpu") if isinstance(sample.get("cpu"), dict) else {}
    for key in ("percent", "user", "system", "iowait", "steal"):
        add(f"cpu.{key}", cpu.get(key))
    load = sample.get("load") if isinstance(sample.get("load"), list) else []
    for key, value in zip(("load.1", "load.5", "load.15"), load, strict=False):
        add(key, value)
    memory = sample.get("memory") if isinstance(sample.get("memory"), dict) else {}
    add("mem.used_percent", memory.get("usedPercent"))
    add("mem.used", memory.get("used"))
    add("mem.available", memory.get("available"))
    add("swap.used", memory.get("swapUsed"))
    add("swap.used_percent", memory.get("swapUsedPercent"))
    for mount in _dicts(sample.get("mounts")):
        name = _target(mount.get("mount"))
        if name:
            add("disk.used_percent", mount.get("usedPercent"), name)
            add("disk.used", mount.get("used"), name)
            add("disk.free", mount.get("free"), name)
            add("disk.inodes_percent", mount.get("inodesUsedPercent"), name)
    for disk in _dicts(sample.get("disks")):
        name = _target(disk.get("device"))
        if name:
            add("diskio.read", disk.get("readBps"), name)
            add("diskio.write", disk.get("writeBps"), name)
            add("diskio.util", disk.get("util"), name)
    for iface in _dicts(sample.get("net")):
        name = _target(iface.get("iface"))
        if name:
            add("net.rx", iface.get("rxBps"), name)
            add("net.tx", iface.get("txBps"), name)
            add("net.errors", iface.get("errors"), name)
    processes = sample.get("processes") if isinstance(sample.get("processes"), dict) else {}
    add("procs.total", processes.get("total"))
    add("procs.running", processes.get("running"))
    add("procs.blocked", processes.get("blocked"))
    fds = sample.get("fds") if isinstance(sample.get("fds"), dict) else {}
    add("fds.used", fds.get("used"))
    return out


ACTIVE_STATES = {"active", "reloading", "activating"}


def project_points(sample: dict) -> list[tuple[str, str, float]]:
    """(metric, target, value) of a `project` sample (units, folders, databases) and the project totals."""
    out: list[tuple[str, str, float]] = []

    def add(metric: str, value, target: str = "") -> None:
        number = _num(value)
        if number is not None:
            out.append((metric, target, number))

    cpu_total = memory_total = None
    for unit in _dicts(sample.get("units")):
        name = _target(unit.get("name"))
        if not name or unit.get("load") == "not-found":
            continue
        add("unit.cpu", unit.get("cpu"), name)
        add("unit.memory", unit.get("memory"), name)
        add("unit.io_read", unit.get("ioReadBps"), name)
        add("unit.io_write", unit.get("ioWriteBps"), name)
        add("unit.pids", unit.get("pids"), name)
        add("unit.restarts", unit.get("restarts"), name)
        if isinstance(unit.get("active"), str):
            add("unit.up", 1 if unit["active"] in ACTIVE_STATES else 0, name)
        if _num(unit.get("cpu")) is not None:
            cpu_total = (cpu_total or 0) + unit["cpu"]
        if _num(unit.get("memory")) is not None:
            memory_total = (memory_total or 0) + unit["memory"]
    add("project.cpu", cpu_total)
    add("project.memory", memory_total)
    for path in _dicts(sample.get("paths")):
        name = _target(path.get("path"))
        if name:
            add("path.bytes", path.get("bytes"), name)
            add("path.files", path.get("files"), name)
    for db in _dicts(sample.get("databases")):
        name = _target(db.get("name"))
        if name:
            add("db.size", db.get("size"), name)
            add("db.connections", db.get("connections"), name)
            add("db.commits", db.get("commitsPerSec"), name)
            add("db.rollbacks", db.get("rollbacksPerSec"), name)
            add("db.deadlocks", db.get("deadlocks"), name)
    return out


def nginx_points(sample: dict) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    vhost = _target(sample.get("vhost"))
    if not vhost:
        return out

    def add(metric: str, value) -> None:
        number = _num(value)
        if number is not None:
            out.append((metric, vhost, number))

    add("http.requests", sample.get("requests"))
    status = sample.get("status") if isinstance(sample.get("status"), dict) else {}
    for klass in ("2xx", "3xx", "4xx", "5xx"):
        add(f"http.{klass}", status.get(klass))
    add("http.bytes", sample.get("bytes"))
    latency = sample.get("latency") if isinstance(sample.get("latency"), dict) else {}
    add("http.p50", latency.get("p50"))
    add("http.p95", latency.get("p95"))
    add("http.max", latency.get("max"))
    return out


def _dicts(value) -> list[dict]:
    return [v for v in value[:64] if isinstance(v, dict)] if isinstance(value, list) else []


def _target(value) -> str:
    return value.strip()[:200] if isinstance(value, str) else ""
