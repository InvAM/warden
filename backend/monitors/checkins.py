"""Cron check-ins: monitor upsert from `monitor_config`, the check-in state machine, missed / timeout
detection and incident thresholds.

State machine (per monitor environment):

- a new check-in (`in_progress`, `ok` or `error`) records `expected_time` (the environment's `next_checkin`)
  and moves `next_checkin` to the next scheduled time after now;
- `ok` / `error` with the `check_in_id` of an `in_progress` check-in closes it (duration = elapsed time unless
  the client sends one); without an id (nil UUID or `latest`) it closes the newest `in_progress` one, else it is
  a new check-in (heartbeat);
- updates to a finished check-in are ignored (a late result for a `timeout` only records its duration);
- the worker marks `in_progress` check-ins older than `max_runtime` as `timeout`, and inserts a `missed`
  check-in when nothing arrived by `next_checkin + checkin_margin`;
- after `failure_issue_threshold` consecutive failures (error/missed/timeout) an incident opens; after
  `recovery_threshold` consecutive `ok` it resolves. Both notify (unless the monitor is muted). "Consecutive"
  follows the runs' start times (a missed check-in sits at its expected time), so a run that finishes or times
  out late never overrides a newer result.
"""

import logging
import re
import uuid
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.text import slugify

from orgs.models import Project
from orgs.services import assignable_user

from . import notify
from .models import (
    FAILURE_STATUSES,
    TERMINAL_STATUSES,
    CheckIn,
    CheckInStatus,
    EnvironmentStatus,
    Monitor,
    MonitorEnvironment,
    MonitorIncident,
    MonitorNotificationKind,
    MonitorStatus,
    PendingCheckIn,
)
from .schedule import ScheduleError, parse_schedule

logger = logging.getLogger("warden.monitors")

MAX_MONITORS_PER_PROJECT = 1000
MAX_MISSED_PER_PASS = 10
MAX_THRESHOLD = 720
# Closing check-ins for unknown monitors are kept this long, waiting for the check-in with `monitor_config`.
PENDING_TTL = timedelta(minutes=10)
MAX_PENDING_PER_PROJECT = 200
CLIENT_STATUSES = (CheckInStatus.IN_PROGRESS, CheckInStatus.OK, CheckInStatus.ERROR)
_TRACE_RE = re.compile(r"^[0-9a-f]{32}$")
STATUS_LABELS = {
    "ok": "OK",
    "error": "error",
    "missed": "check-in perdido",
    "timeout": "timeout",
    "in_progress": "en curso",
}


class CheckInError(Exception):
    """Rejected check-in (`status` 400/404, Spanish `detail`)."""

    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def normalize_slug(raw) -> str:
    return slugify(str(raw or "").strip().lower())[:50].strip("-")


def _positive_int(value, field: str, default: int | None, maximum: int) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
        raise CheckInError(f"`{field}` debe ser un entero entre 1 y {maximum}.")
    return value


def parse_monitor_config(raw) -> dict:
    """Validate a Sentry `monitor_config` and return model field values (schedule fields included)."""
    if not isinstance(raw, dict):
        raise CheckInError("`monitor_config` debe ser un objeto.")
    try:
        schedule = parse_schedule(raw.get("schedule"), raw.get("timezone") or "UTC")
    except ScheduleError as exc:
        raise CheckInError(str(exc)) from None
    fields = {
        "schedule": schedule,
        "checkin_margin": _positive_int(raw.get("checkin_margin"), "checkin_margin", 1, 40_320),
        "max_runtime": _positive_int(raw.get("max_runtime"), "max_runtime", 30, 40_320),
        "failure_issue_threshold": _positive_int(
            raw.get("failure_issue_threshold"), "failure_issue_threshold", 1, MAX_THRESHOLD
        ),
        "recovery_threshold": _positive_int(raw.get("recovery_threshold"), "recovery_threshold", 1, MAX_THRESHOLD),
    }
    if isinstance(raw.get("owner"), str):
        fields["owner"] = raw["owner"]
    return fields


def resolve_owner(project: Project, value: str):
    """`user:<email>`, `user:<id>` or a bare email -> org member user (others, e.g. teams, are ignored)."""
    value = (value or "").strip()
    if value.lower().startswith("user:"):
        value = value[5:]
    if not (value.isdigit() or "@" in value):
        return None
    return assignable_user(project.organization, value)


def _apply_config(monitor: Monitor, config: dict) -> list[str]:
    changed = []
    schedule = config["schedule"]
    if monitor.pk is None or monitor.schedule != schedule:
        monitor.apply_schedule(schedule)
        changed += ["schedule_type", "crontab", "interval_value", "interval_unit", "timezone"]
    for field in ("checkin_margin", "max_runtime", "failure_issue_threshold", "recovery_threshold"):
        if getattr(monitor, field) != config[field]:
            setattr(monitor, field, config[field])
            changed.append(field)
    if "owner" in config:
        owner = resolve_owner(monitor.project, config["owner"])
        if owner is not None and monitor.owner_id != owner.pk:
            monitor.owner = owner
            changed.append("owner")
    return changed


def upsert_monitor(project: Project, slug: str, raw_config) -> Monitor | None:
    """Return the project's monitor `slug`, creating/updating it from `monitor_config` when given."""
    monitor = Monitor.objects.filter(project=project, slug=slug).first()
    if raw_config is None:
        return monitor
    config = parse_monitor_config(raw_config)
    if monitor is not None:
        changed = _apply_config(monitor, config)
        if changed:
            monitor.save(update_fields=[*changed, "updated_at"])
            _reschedule(monitor)
        return monitor
    if Monitor.objects.filter(project=project).count() >= MAX_MONITORS_PER_PROJECT:
        raise CheckInError("El proyecto alcanzó el máximo de monitores cron.", 400)
    monitor = Monitor(project=project, slug=slug, name=slug)
    _apply_config(monitor, config)
    try:
        with transaction.atomic():
            monitor.save()
    except IntegrityError:  # created concurrently by another check-in
        return Monitor.objects.get(project=project, slug=slug)
    return monitor


def _reschedule(monitor: Monitor) -> None:
    """After a schedule change, recompute the next expected check-in from the last one."""
    schedule = monitor.schedule
    for env in monitor.environments.filter(last_checkin__isnull=False):
        env.next_checkin = schedule.next_after(max(env.last_checkin, timezone.now()))
        env.save(update_fields=["next_checkin"])


def _locked_environment(monitor: Monitor, name: str) -> MonitorEnvironment:
    env, _ = MonitorEnvironment.objects.get_or_create(monitor=monitor, environment=name)
    locked = MonitorEnvironment.objects.select_for_update().select_related("monitor__project__organization")
    return locked.get(pk=env.pk)


def _parse_check_in_id(raw) -> uuid.UUID | None:
    """None = no id / nil UUID / "latest" (use the newest in-progress check-in)."""
    if raw is None or raw == "" or (isinstance(raw, str) and raw.strip().lower() == "latest"):
        return None
    try:
        value = uuid.UUID(str(raw).strip())
    except ValueError:
        raise CheckInError("`check_in_id` debe ser un UUID.") from None
    return None if value.int == 0 else value


def _parse_duration(raw) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise CheckInError("`duration` debe ser un número (segundos).") from None
    if value != value or value < 0 or value > 10_000_000:  # NaN / negative / absurd
        raise CheckInError("`duration` fuera de rango.")
    return value


def _trace_id(payload: dict) -> str:
    contexts = payload.get("contexts")
    trace = contexts.get("trace") if isinstance(contexts, dict) else None
    value = trace.get("trace_id") if isinstance(trace, dict) else None
    value = str(value or "").replace("-", "").lower()
    return value if _TRACE_RE.match(value) else ""


def process_checkin(project: Project, payload: dict, now: datetime | None = None) -> CheckIn | None:
    """Apply one check-in. Returns the stored check-in, or None when the monitor is paused."""
    if not isinstance(payload, dict):
        raise CheckInError("El check-in debe ser un objeto JSON.")
    now = now or timezone.now()
    status = str(payload.get("status") or "").lower()
    if status not in CLIENT_STATUSES:
        raise CheckInError("`status` debe ser in_progress, ok o error.")
    slug = normalize_slug(payload.get("monitor_slug"))
    if not slug:
        raise CheckInError("Falta `monitor_slug`.")
    check_in_id = _parse_check_in_id(payload.get("check_in_id"))
    duration = _parse_duration(payload.get("duration"))
    environment = str(payload.get("environment") or "production").strip()[:64] or "production"

    existed = Monitor.objects.filter(project=project, slug=slug).exists()
    monitor = upsert_monitor(project, slug, payload.get("monitor_config"))
    if monitor is None:
        if check_in_id is not None and status != CheckInStatus.IN_PROGRESS:
            _buffer_pending(project, slug, payload, now)
        raise CheckInError(f"Monitor no encontrado: {slug}. Créalo en Warden o envía `monitor_config`.", 404)
    if monitor.status == MonitorStatus.PAUSED:
        return None
    checkin = _apply_checkin(monitor, payload, status, check_in_id, duration, environment, now)
    if not existed:
        _replay_pending(project, slug, now)
    return checkin


def _buffer_pending(project: Project, slug: str, payload: dict, now: datetime) -> None:
    if PendingCheckIn.objects.filter(project=project).count() >= MAX_PENDING_PER_PROJECT:
        return
    clean = {k: payload.get(k) for k in ("check_in_id", "status", "duration", "environment", "release", "contexts")}
    PendingCheckIn.objects.create(project=project, monitor_slug=slug, payload=clean, created_at=now)


def _replay_pending(project: Project, slug: str, now: datetime) -> None:
    pending = list(PendingCheckIn.objects.filter(project=project, monitor_slug=slug, created_at__gte=now - PENDING_TTL))
    PendingCheckIn.objects.filter(project=project, monitor_slug=slug).delete()
    for item in pending:
        try:
            process_checkin(project, {**item.payload, "monitor_slug": slug}, now=now)
        except CheckInError as exc:  # pragma: no cover (validated when buffered)
            logger.info("pending check-in dropped (project %s): %s", project.pk, exc.detail)


def _apply_checkin(monitor, payload, status, check_in_id, duration, environment, now) -> CheckIn:

    with transaction.atomic():
        env = _locked_environment(monitor, environment)
        existing = None
        if check_in_id is not None:
            existing = CheckIn.objects.filter(monitor=monitor, check_in_id=check_in_id).order_by("-id").first()
        elif status != CheckInStatus.IN_PROGRESS:
            existing = (
                CheckIn.objects.filter(monitor_environment=env, status=CheckInStatus.IN_PROGRESS)
                .order_by("-created_at", "-id")
                .first()
            )

        if existing is not None:
            return _update_existing(env, existing, status, duration, now)

        checkin = CheckIn.objects.create(
            monitor=monitor,
            monitor_environment=env,
            check_in_id=check_in_id or uuid.uuid4(),
            status=status,
            duration=None if status == CheckInStatus.IN_PROGRESS else duration,
            expected_time=env.next_checkin,
            trace_id=_trace_id(payload),
            release=str(payload.get("release") or "")[:250],
            created_at=now,
            updated_at=now,
        )
        env.last_checkin = now
        env.next_checkin = monitor.schedule.next_after(now)
        fields = ["last_checkin", "next_checkin"]
        if status != CheckInStatus.IN_PROGRESS:
            env.status = status
            fields.append("status")
        env.save(update_fields=fields)
        if status != CheckInStatus.IN_PROGRESS:
            evaluate_thresholds(env, checkin, now)
        return checkin


def _update_existing(env, checkin: CheckIn, status: str, duration: float | None, now: datetime) -> CheckIn:
    if checkin.status != CheckInStatus.IN_PROGRESS:
        if checkin.status == CheckInStatus.TIMEOUT and status != CheckInStatus.IN_PROGRESS and checkin.duration is None:
            checkin.duration = duration if duration is not None else (now - checkin.created_at).total_seconds()
            checkin.save(update_fields=["duration"])
        return checkin
    if status == CheckInStatus.IN_PROGRESS:  # repeated in_progress: heartbeat
        checkin.updated_at = now
        checkin.save(update_fields=["updated_at"])
        return checkin
    checkin.status = status
    checkin.duration = duration if duration is not None else max(0.0, (now - checkin.created_at).total_seconds())
    checkin.updated_at = now
    checkin.save(update_fields=["status", "duration", "updated_at"])
    sync_environment_status(env)
    evaluate_thresholds(env, checkin, now)
    return checkin


def sync_environment_status(env: MonitorEnvironment) -> None:
    """The environment shows the result of its most recent run (by start time), not the last one to finish."""
    latest = (
        CheckIn.objects.filter(monitor_environment=env, status__in=TERMINAL_STATUSES)
        .order_by("-created_at", "-id")
        .values_list("status", flat=True)
        .first()
    )
    if latest and env.status != latest:
        env.status = latest
        env.save(update_fields=["status"])


# --- incidents -----------------------------------------------------------------------------------


def evaluate_thresholds(env: MonitorEnvironment, checkin: CheckIn, now: datetime) -> MonitorIncident | None:
    """Open/resolve the environment's incident after a finished check-in (caller holds the env lock)."""
    monitor = env.monitor
    need_fail = max(1, monitor.failure_issue_threshold)
    need_ok = max(1, monitor.recovery_threshold)
    recent = list(
        CheckIn.objects.filter(monitor_environment=env, status__in=TERMINAL_STATUSES)
        .order_by("-created_at", "-id")
        .values_list("id", "status", "created_at")[: max(need_fail, need_ok)]
    )
    incident = MonitorIncident.objects.filter(monitor_environment=env, resolved_at__isnull=True).first()
    if incident is None:
        window = recent[:need_fail]
        if len(window) == need_fail and all(s in FAILURE_STATUSES for _, s, _ in window):
            incident = MonitorIncident.objects.create(
                monitor=monitor,
                monitor_environment=env,
                started_at=min(created for _, _, created in window),
                opening_checkin=checkin,
                failure_status=checkin.status,
            )
            _notify_failure(env, incident, checkin, need_fail)
            return incident
        return None
    window = recent[:need_ok]
    if len(window) == need_ok and all(s == CheckInStatus.OK for _, s, _ in window):
        incident.resolved_at = now
        incident.resolving_checkin = checkin
        incident.save(update_fields=["resolved_at", "resolving_checkin"])
        _notify_recovery(env, incident)
    return incident


def _monitor_info(monitor: Monitor, env: MonitorEnvironment) -> dict:
    return {
        "slug": monitor.slug,
        "name": monitor.name,
        "environment": env.environment,
        "schedule": monitor.schedule.as_config(),
        "timezone": monitor.timezone,
    }


def _incident_info(incident: MonitorIncident) -> dict:
    return {
        "id": incident.pk,
        "startedAt": incident.started_at.isoformat(),
        "resolvedAt": incident.resolved_at.isoformat() if incident.resolved_at else None,
        "failureStatus": incident.failure_status,
    }


def _notify_failure(env, incident, checkin: CheckIn, failures: int) -> None:
    monitor = env.monitor
    reason = STATUS_LABELS.get(checkin.status, checkin.status)
    plural = "fallo consecutivo" if failures == 1 else "fallos consecutivos"
    notify.queue(
        MonitorNotificationKind.CRON_FAILURE,
        monitor,
        subject=f"[Warden] {monitor.project.name} · Cron fallando: {monitor.name} ({env.environment})",
        headline=f"El cron «{monitor.name}» está fallando en {env.environment}",
        details=[
            ("Proyecto", monitor.project.name),
            ("Monitor", monitor.slug),
            ("Entorno", env.environment),
            ("Último resultado", reason),
            ("Fallos", f"{failures} {plural}"),
            ("Horario", f"{monitor.schedule.describe()} ({monitor.timezone})"),
        ],
        url=notify.cron_url(monitor),
        extra={"monitor": _monitor_info(monitor, env), "incident": _incident_info(incident)},
    )


def _notify_recovery(env, incident) -> None:
    monitor = env.monitor
    minutes = int((incident.resolved_at - incident.started_at).total_seconds() // 60)
    notify.queue(
        MonitorNotificationKind.CRON_RECOVERY,
        monitor,
        subject=f"[Warden] {monitor.project.name} · Cron recuperado: {monitor.name} ({env.environment})",
        headline=f"El cron «{monitor.name}» se recuperó en {env.environment}",
        details=[
            ("Proyecto", monitor.project.name),
            ("Monitor", monitor.slug),
            ("Entorno", env.environment),
            ("Duración del incidente", f"{minutes} min"),
        ],
        url=notify.cron_url(monitor),
        extra={"monitor": _monitor_info(monitor, env), "incident": _incident_info(incident)},
    )


# --- periodic detection --------------------------------------------------------------------------


def detect_missed(now: datetime | None = None) -> int:
    """Insert `missed` check-ins for environments whose expected check-in + margin has passed."""
    now = now or timezone.now()
    created = 0
    candidates = MonitorEnvironment.objects.filter(
        monitor__status=MonitorStatus.ACTIVE, next_checkin__isnull=False, next_checkin__lt=now
    ).values_list("pk", "next_checkin", "monitor__checkin_margin")
    for pk, next_checkin, margin in list(candidates[:1000]):
        if next_checkin + timedelta(minutes=max(1, margin)) > now:
            continue
        created += _mark_missed(pk, now)
    return created


def _mark_missed(env_pk: int, now: datetime) -> int:
    created = 0
    with transaction.atomic():
        env = (
            MonitorEnvironment.objects.select_for_update()
            .select_related("monitor__project__organization")
            .filter(pk=env_pk)
            .first()
        )
        if env is None or env.next_checkin is None:
            return 0
        monitor = env.monitor
        margin = timedelta(minutes=max(1, monitor.checkin_margin))
        schedule = monitor.schedule
        while env.next_checkin + margin <= now and created < MAX_MISSED_PER_PASS:
            expected = env.next_checkin
            checkin = CheckIn.objects.create(
                monitor=monitor,
                monitor_environment=env,
                status=CheckInStatus.MISSED,
                expected_time=expected,
                created_at=expected,
                updated_at=now,
            )
            created += 1
            env.status = EnvironmentStatus.MISSED
            env.next_checkin = schedule.next_after(expected)
            env.save(update_fields=["status", "next_checkin"])
            evaluate_thresholds(env, checkin, now)
        if env.next_checkin + margin <= now:
            # Long outage (or worker downtime): skip ahead instead of back-filling every slot.
            env.next_checkin = schedule.next_after(now)
            env.save(update_fields=["next_checkin"])
    return created


def detect_timeouts(now: datetime | None = None) -> int:
    """Mark `in_progress` check-ins that exceeded the monitor's `max_runtime` as `timeout`."""
    now = now or timezone.now()
    count = 0
    candidates = CheckIn.objects.filter(
        status=CheckInStatus.IN_PROGRESS,
        monitor__status=MonitorStatus.ACTIVE,
        created_at__lt=now - timedelta(minutes=1),
    ).values_list("pk", "created_at", "monitor__max_runtime", "monitor_environment_id")
    for pk, created_at, max_runtime, env_pk in list(candidates.order_by("created_at")[:1000]):
        if created_at + timedelta(minutes=max(1, max_runtime)) > now:
            continue
        with transaction.atomic():
            env = (
                MonitorEnvironment.objects.select_for_update()
                .select_related("monitor__project__organization")
                .get(pk=env_pk)
            )
            checkin = CheckIn.objects.filter(pk=pk, status=CheckInStatus.IN_PROGRESS).first()
            if checkin is None:
                continue
            checkin.status = CheckInStatus.TIMEOUT
            checkin.updated_at = now
            checkin.save(update_fields=["status", "updated_at"])
            sync_environment_status(env)
            evaluate_thresholds(env, checkin, now)
            count += 1
    return count
