"""Storing a warden-agent metrics request (`POST /agent/v1/metrics`).

Steps:
1. per-minute request rate limit of the project (429 with `Retry-After`; the agent retries later);
2. validation of the host block and the samples (unknown fields are ignored, bad values skipped);
3. privacy scrubbers (`ingest.hooks.run_payload_scrubbers(ctx, "server_metrics", ...)`) on every name that is
   stored: host name and labels, units, mounts, folders, vhosts... A scrubber failure drops the request (fail closed);
4. the host (by organization + name) and the host <-> project link, with their latest values (`current`);
5. series (created up to `max_series_per_host`) and one upsert per point into the minute
   (`n`, `sum`, `min`, `max`, `last` are merged, so a minute sent twice adds up);
6. restarted services are compared with the previous sample (restart notices, see `alerting.py`).
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from ingest.errors import BadRequest, RateLimited
from ingest.hooks import DropEvent, run_payload_scrubbers

from . import catalog, conf
from .models import DirtyHour, Host, HostProject, MetricRateWindow, MinutePoint, Series

logger = logging.getLogger("warden.servers")

NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
LABEL_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
MAX_LABELS = 15


class MetricsRateLimited(RateLimited):
    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.detail = "El proyecto superó su límite de envíos de métricas por minuto."
        self.args = (self.detail,)

    @property
    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after)}


@dataclass
class StoreResult:
    host: Host | None = None
    points: int = 0
    skipped: int = 0
    restarts: list[dict] = field(default_factory=list)


def consume_rate(project) -> None:
    limit = conf.rate_limit()
    if not limit:
        return
    now = timezone.now()
    window = now.replace(second=0, microsecond=0)
    windows = MetricRateWindow.objects.filter(project=project, window_start=window)
    with transaction.atomic():
        if not windows.update(count=F("count") + 1):
            try:
                with transaction.atomic():
                    MetricRateWindow.objects.create(project=project, window_start=window, count=1)
            except IntegrityError:
                windows.update(count=F("count") + 1)
        current = windows.values_list("count", flat=True).get()
    if current > limit:
        raise MetricsRateLimited(retry_after=max(1, 60 - now.second))


def _text(value, limit: int = 200) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _int(value, minimum: int = 0, maximum: int = 2**62) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = int(value)
    return value if minimum <= value <= maximum else None


def _when(value) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def parse_host(raw) -> dict:
    if not isinstance(raw, dict):
        raise BadRequest("Falta `host` (el agente envía el nombre del servidor).")
    name = _text(raw.get("name"), 100)
    if not NAME_RE.match(name):
        raise BadRequest("`host.name` inválido (letras, números, _ . : -, hasta 100).")
    labels = {}
    if isinstance(raw.get("labels"), dict):
        for key, value in list(raw["labels"].items())[:MAX_LABELS]:
            if LABEL_RE.match(str(key)) and isinstance(value, str | int | float) and not isinstance(value, bool):
                labels[str(key)] = str(value)[:200]
    boot = _when(raw.get("bootTime"))
    return {
        "name": name,
        "hostname": _text(raw.get("hostname")),
        "os": _text(raw.get("os")),
        "kernel": _text(raw.get("kernel")),
        "agent_version": _text(raw.get("agentVersion"), 32),
        "cpu_count": _int(raw.get("cpuCount"), 1, 32767),
        "mem_total": _int(raw.get("memTotal"), 1),
        "boot_time": boot,
        "labels": labels,
    }


def parse_samples(raw, now: datetime) -> list[dict]:
    if not isinstance(raw, list):
        raise BadRequest("`samples` debe ser una lista.")
    if len(raw) > conf.max_samples():
        raise BadRequest(f"Demasiadas muestras en un envío (máximo {conf.max_samples()}).")
    oldest = now - timedelta(days=conf.max_retention_days())
    newest = now + timedelta(seconds=conf.max_future_seconds())
    out = []
    for sample in raw:
        if not isinstance(sample, dict) or sample.get("kind") not in ("host", "project", "nginx"):
            continue
        when = _when(sample.get("ts"))
        if when is None or when < oldest:
            continue
        if when > newest:
            when = now
        out.append({**sample, "_at": when})
    return out


# --- privacy -------------------------------------------------------------------------------------------------


def _names(host: dict, samples: list[dict]) -> list[str]:
    """Every free-text name that ends up stored (host facts, labels, units, mounts, folders, vhosts...)."""
    names = [host["name"], host["hostname"], host["os"], host["kernel"], *host["labels"].values()]
    for sample in samples:
        for key, field_name in (
            ("mounts", "mount"),
            ("disks", "device"),
            ("net", "iface"),
            ("units", "name"),
            ("paths", "path"),
            ("databases", "name"),
        ):
            for item in catalog._dicts(sample.get(key)):
                if isinstance(item.get(field_name), str):
                    names.append(item[field_name])
        if isinstance(sample.get("vhost"), str):
            names.append(sample["vhost"])
    return list(dict.fromkeys(n for n in names if n))


def scrub(ctx, host: dict, samples: list[dict]) -> tuple[dict, list[dict]]:
    """Run the payload scrubbers on the stored names; raise DropEvent when one fails (fail closed)."""
    names = _names(host, samples)
    payload = {"names": list(names)}
    run_payload_scrubbers(ctx, "server_metrics", payload)
    scrubbed = payload.get("names")
    if not isinstance(scrubbed, list) or len(scrubbed) != len(names):
        raise DropEvent("scrub_failed")
    mapping = {a: b if isinstance(b, str) else "" for a, b in zip(names, scrubbed, strict=True) if a != b}
    if not mapping:
        return host, samples

    def fix(value):
        return mapping.get(value, value) if isinstance(value, str) else value

    host = {**host, **{k: fix(host[k]) for k in ("hostname", "os", "kernel")}}
    host["labels"] = {k: fix(v) for k, v in host["labels"].items()}
    if host["name"] in mapping:
        raise DropEvent("scrub_failed")  # the identity of the host cannot change
    out = []
    for sample in samples:
        sample = dict(sample)
        for key in ("mounts", "disks", "net", "units", "paths", "databases"):
            if isinstance(sample.get(key), list):
                sample[key] = [{k: fix(v) for k, v in item.items()} for item in catalog._dicts(sample[key])]
        if "vhost" in sample:
            sample["vhost"] = fix(sample["vhost"])
        out.append(sample)
    return host, out


# --- storage -------------------------------------------------------------------------------------------------


def _upsert_host(project, data: dict, now: datetime) -> Host:
    organization_id = project.organization_id
    fields = {k: v for k, v in data.items() if k != "name"}
    host = Host.objects.filter(organization_id=organization_id, name=data["name"]).first()
    if host is None:
        if Host.objects.filter(organization_id=organization_id).count() >= conf.max_hosts_per_org():
            raise BadRequest("La organización alcanzó su máximo de servidores.")
        try:
            with transaction.atomic():
                return Host.objects.create(
                    organization_id=organization_id, name=data["name"], first_seen=now, last_seen=now, **fields
                )
        except IntegrityError:
            host = Host.objects.get(organization_id=organization_id, name=data["name"])
    for key, value in fields.items():
        if value not in (None, "") or key == "labels":
            setattr(host, key, value)
    host.last_seen = now
    host.save()
    return host


def _series_ids(host: Host, project, wanted: set[tuple[bool, str, str]], now: datetime) -> dict[tuple, int]:
    """{(is_project, metric, target): series id}, creating missing series up to the host's limit."""
    qs = Series.objects.filter(host=host).filter(Q(project__isnull=True) | Q(project=project))
    existing = {
        (pid is not None, metric, target): sid
        for sid, pid, metric, target in qs.values_list("id", "project_id", "metric", "target")
        if pid is None or pid == project.pk
    }
    missing = [key for key in wanted if key not in existing]
    if missing:
        room = conf.max_series_per_host() - Series.objects.filter(host=host).count()
        if room > 0:
            Series.objects.bulk_create(
                [
                    Series(host=host, project=project if is_project else None, metric=m, target=t, last_seen=now)
                    for is_project, m, t in sorted(missing)[:room]
                ],
                ignore_conflicts=True,
            )
            existing.update(
                {
                    (pid is not None, metric, target): sid
                    for sid, pid, metric, target in qs.values_list("id", "project_id", "metric", "target")
                    if pid is None or pid == project.pk
                }
            )
        else:
            logger.warning("servers: host %s reached %d series", host.pk, conf.max_series_per_host())
    used = [existing[k] for k in wanted if k in existing]
    if used:
        Series.objects.filter(pk__in=used, last_seen__lt=now - timedelta(minutes=10)).update(last_seen=now)
    return existing


def upsert_points(model, rows: list[tuple[int, datetime, float]]) -> None:
    """Merge (series id, minute, value) into points: one multi-row INSERT ... ON CONFLICT per chunk."""
    if not rows:
        return
    merged: dict[tuple[int, datetime], list[float]] = {}
    for sid, ts, value in rows:
        point = merged.get((sid, ts))
        if point is None:
            merged[(sid, ts)] = [1, value, value, value, value]
        else:
            point[0] += 1
            point[1] += value
            point[2] = min(point[2], value)
            point[3] = max(point[3], value)
            point[4] = value
    table = connection.ops.quote_name(model._meta.db_table)
    least, greatest = ("LEAST", "GREATEST") if connection.vendor == "postgresql" else ("MIN", "MAX")
    items = list(merged.items())
    for start in range(0, len(items), 500):
        chunk = items[start : start + 500]
        values = ", ".join(["(%s, %s, %s, %s, %s, %s, %s)"] * len(chunk))
        params: list = []
        for (sid, ts), (n, total, low, high, last) in chunk:
            params += [sid, connection.ops.adapt_datetimefield_value(ts), n, total, low, high, last]
        sql = (
            f"INSERT INTO {table} (series_id, ts, n, sum, min, max, last) VALUES {values} "
            f"ON CONFLICT (series_id, ts) DO UPDATE SET n = {table}.n + excluded.n, "
            f"sum = {table}.sum + excluded.sum, min = {least}({table}.min, excluded.min), "
            f"max = {greatest}({table}.max, excluded.max), last = excluded.last"
        )
        with connection.cursor() as cursor:
            cursor.execute(sql, params)


def _minute(when: datetime) -> datetime:
    return when.replace(second=0, microsecond=0)


def _unit_restarts(previous: dict, units: list[dict], host: Host, project) -> list[dict]:
    """Units whose main process started again (new start time or more automatic restarts) since the last sample."""
    before = {u.get("name"): u for u in previous.get("units") or [] if isinstance(u, dict)}
    out = []
    for unit in units:
        old = before.get(unit.get("name"))
        if old is None:
            continue
        restarts, old_restarts = _int(unit.get("restarts")), _int(old.get("restarts"))
        started, old_started = _int(unit.get("startedAt")), _int(old.get("startedAt"))
        more = restarts is not None and old_restarts is not None and restarts > old_restarts
        moved = started is not None and old_started is not None and started > old_started + 5
        if more or moved:
            out.append({"host": host, "project": project, "unit": unit.get("name"), "restarts": restarts})
    return out


def _host_summary(sample: dict) -> dict:
    keys = ("cpu", "cpuCount", "load", "memory", "mounts", "disks", "net", "uptime", "processes", "fds")
    return {k: sample.get(k) for k in keys}


def store(ctx, body, now: datetime | None = None) -> StoreResult:
    now = now or timezone.now()
    project = ctx.project
    if not isinstance(body, dict):
        raise BadRequest("Se esperaba un objeto JSON.")
    consume_rate(project)
    host_data = parse_host(body.get("host"))
    samples = parse_samples(body.get("samples", []), now)
    host_data, samples = scrub(ctx, host_data, samples)
    result = StoreResult()
    with transaction.atomic():
        host = _upsert_host(project, host_data, now)
        result.host = host
        link = HostProject.objects.select_for_update().filter(host=host, project=project).first()
        if link is None:
            try:
                with transaction.atomic():
                    link = HostProject.objects.create(host=host, project=project, first_seen=now, last_seen=now)
            except IntegrityError:
                link = HostProject.objects.get(host=host, project=project)
        points: list[tuple[bool, str, str, datetime, float]] = []
        current = dict(link.current or {})
        host_current = None
        for sample in samples:
            at = sample["_at"]
            if sample["kind"] == "host":
                points += [(False, m, t, _minute(at), v) for m, t, v in catalog.host_points(sample)]
                if host.current_at is None or at >= host.current_at:
                    host_current = (at, _host_summary(sample))
            elif sample["kind"] == "project":
                points += [(True, m, t, _minute(at), v) for m, t, v in catalog.project_points(sample)]
                if at.isoformat() >= (current.get("at") or ""):
                    units = catalog._dicts(sample.get("units"))
                    result.restarts += _unit_restarts(current, units, host, project)
                    current.update(
                        {
                            "at": at.isoformat(),
                            "units": units,
                            "paths": catalog._dicts(sample.get("paths")),
                            "databases": catalog._dicts(sample.get("databases")),
                        }
                    )
            else:
                points += [(True, m, t, _minute(at), v) for m, t, v in catalog.nginx_points(sample)]
                vhost = catalog._target(sample.get("vhost"))
                if vhost:
                    vhosts = dict(current.get("vhosts") or {})
                    if (vhosts.get(vhost) or {}).get("minute", "") <= at.isoformat():
                        vhosts[vhost] = {
                            "minute": at.isoformat(),
                            "requests": sample.get("requests"),
                            "status": sample.get("status"),
                            "latency": sample.get("latency"),
                        }
                    current["vhosts"] = dict(list(vhosts.items())[-16:])
        if host_current is not None:
            Host.objects.filter(pk=host.pk).update(current=host_current[1], current_at=host_current[0])
            host.current, host.current_at = host_current[1], host_current[0]
        link.current = current
        link.last_seen = now
        link.save(update_fields=["current", "last_seen"])
        ids = _series_ids(host, project, {(p, m, t) for p, m, t, _, _ in points}, now)
        rows = [(ids[(p, m, t)], ts, v) for p, m, t, ts, v in points if (p, m, t) in ids]
        result.points, result.skipped = len(rows), len(points) - len(rows)
        upsert_points(MinutePoint, rows)
        late = {ts.replace(minute=0) for _, ts, _ in rows if ts < now - timedelta(hours=2)}
        if late:
            DirtyHour.objects.bulk_create([DirtyHour(ts=ts) for ts in late], ignore_conflicts=True)
    return result
