"""Worker jobs: per-project retention, purge-by-date jobs and the counters' own retention."""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.db import transaction
from django.db.models import Count, Exists, Max, Min, OuterRef
from django.utils import timezone

from issues.models import Event, Issue
from warden.retention import ProjectData, project_data

from .models import PrivacySettings, PurgeJob, PurgeStatus, ScrubStat

logger = logging.getLogger("warden.privacy")

DELETE_BATCH = 1000
# A purge tick stops after this many batches so the sequential worker loop stays responsive.
PURGE_BATCHES_PER_RUN = 20
STATS_RETENTION_DAYS = 90
EVENTS_KIND = "issues.events"

# Spanish labels of the registered data kinds (unknown ones show their registry name).
KIND_LABELS = {
    EVENTS_KIND: "Eventos de error",
    "feedback.user_feedback": "Feedback de usuarios",
    "monitors.checkins": "Check-ins de crons",
    "monitors.uptime_checks": "Resultados de uptime",
    "releases.regressions": "Regresiones por release",
    "replays.replays": "Grabaciones de sesión",
    "replays.segments": "Segmentos de grabación",
    "profiling.profiles": "Perfiles",
    "profiling.transaction_stats": "Estadísticas de perfiles por transacción",
    "profiling.function_stats": "Estadísticas de funciones",
    "performance.transactions": "Transacciones",
    "performance.spans": "Spans",
    "performance.web_vitals": "Web Vitals",
    "logs.entries": "Logs",
}


def register_data_kinds() -> None:
    """Register the existing project data with a timestamp (owning apps may re-register the same names)."""
    from feedback.models import UserFeedback
    from monitors.models import CheckIn, UptimeCheck
    from warden.retention import register_project_data

    register_project_data(EVENTS_KIND, Event, time_field="timestamp")
    register_project_data("feedback.user_feedback", UserFeedback, time_field="created_at")
    register_project_data("monitors.checkins", CheckIn, time_field="created_at", project_field="monitor__project")
    register_project_data(
        "monitors.uptime_checks", UptimeCheck, time_field="checked_at", project_field="monitor__project"
    )


def has_field(kind: ProjectData, name: str) -> bool:
    try:
        kind.model._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return True


def kind_info(kind: ProjectData) -> dict:
    return {
        "id": kind.name,
        "label": KIND_LABELS.get(kind.name, kind.name),
        "supportsEnvironment": has_field(kind, "environment"),
        "supportsUser": kind.model is Event,
    }


def kinds_by_name() -> dict[str, ProjectData]:
    return {kind.name: kind for kind in project_data()}


# --- deletion helpers -------------------------------------------------------------------------


def _delete_batch(queryset, kind: ProjectData) -> tuple[int, set[int]]:
    """Delete up to DELETE_BATCH rows. Returns (rows deleted, issue ids touched for events)."""
    if kind.model is Event:
        rows = list(queryset.values_list("pk", "issue_id")[:DELETE_BATCH])
        ids = [pk for pk, _ in rows]
        issues = {issue_id for _, issue_id in rows}
    else:
        ids = list(queryset.values_list("pk", flat=True)[:DELETE_BATCH])
        issues = set()
    if not ids:
        return 0, issues
    kind.model.objects.filter(pk__in=ids).delete()
    return len(ids), issues


def refresh_issues(issue_ids: set[int]) -> int:
    """Recompute counts/first/last seen of issues that lost events; delete the ones left empty."""
    if not issue_ids:
        return 0
    stats = {
        row["issue_id"]: row
        for row in Event.objects.filter(issue_id__in=issue_ids)
        .values("issue_id")
        .annotate(n=Count("id"), first=Min("timestamp"), last=Max("timestamp"))
    }
    deleted = 0
    for issue_id in issue_ids:
        row = stats.get(issue_id)
        if row is None:
            # Re-check inside the delete: an event may have arrived meanwhile.
            deleted += (
                Issue.objects.filter(pk=issue_id)
                .filter(~Exists(Event.objects.filter(issue=OuterRef("pk"))))
                .delete()[1]
                .get("issues.Issue", 0)
            )
        else:
            Issue.objects.filter(pk=issue_id).update(
                times_seen=row["n"], first_seen=row["first"], last_seen=row["last"]
            )
    return deleted


def delete_orphan_issues(project) -> int:
    """Issues of the project without events (mirrors alerts.worker.cleanup, scoped to one project)."""
    orphans = Issue.objects.filter(project=project).filter(~Exists(Event.objects.filter(issue=OuterRef("pk"))))
    deleted = 0
    while True:
        ids = list(orphans.values_list("id", flat=True)[:DELETE_BATCH])
        if not ids:
            break
        deleted += (
            Issue.objects.filter(id__in=ids)
            .filter(~Exists(Event.objects.filter(issue=OuterRef("pk"))))
            .delete()[1]
            .get("issues.Issue", 0)
        )
        if len(ids) < DELETE_BATCH:
            break
    return deleted


# --- per-project retention ----------------------------------------------------------------------


def apply_retention(now=None) -> dict[int, dict[str, int]]:
    """Delete, for projects with a retention shorter than EVENT_RETENTION_DAYS, every registered row older
    than their cutoff, then their issues left without events. Returns {project_id: {kind: deleted}}."""
    now = now or timezone.now()
    global_days = settings.EVENT_RETENTION_DAYS
    report = {}
    configs = PrivacySettings.objects.filter(retention_days__isnull=False, retention_days__lt=global_days)
    for config in configs.select_related("project"):
        cutoff = now - timedelta(days=config.retention_days)
        stats = {}
        for kind in project_data():
            queryset = kind.for_project(config.project).filter(**{f"{kind.time_field}__lt": cutoff})
            total = 0
            while True:
                deleted, _ = _delete_batch(queryset, kind)
                total += deleted
                if deleted < DELETE_BATCH:
                    break
            if total:
                stats[kind.name] = total
        issues = delete_orphan_issues(config.project)
        if issues:
            stats["issues"] = issues
        if stats:
            logger.info("privacy retention (project %s, %s days): %s", config.project_id, config.retention_days, stats)
            report[config.project_id] = stats
    return report


def cleanup_stats(now=None) -> int:
    now = now or timezone.now()
    return ScrubStat.objects.filter(date__lt=(now - timedelta(days=STATS_RETENTION_DAYS)).date()).delete()[0]


def retention_job() -> None:
    apply_retention()
    cleanup_stats()


# --- purge jobs -------------------------------------------------------------------------------


def purge_queryset(job: PurgeJob, kind: ProjectData):
    """Rows of `kind` covered by the job, or None when the job's filters do not apply to that kind."""
    if job.environment and not has_field(kind, "environment"):
        return None
    if job.erase_user and kind.model is not Event:
        return None
    queryset = kind.for_project(job.project).filter(
        **{f"{kind.time_field}__gte": job.date_from, f"{kind.time_field}__lte": job.date_to}
    )
    if job.environment:
        queryset = queryset.filter(environment=job.environment)
    if job.erase_user:
        queryset = queryset.filter(user_key=user_key_for(job.user_id))
    return queryset


def user_key_for(user_id: str) -> str:
    """`Event.user_key` of events whose user.id is `user_id` (see ingest.normalize._user_key)."""
    return f"id:{user_id}"[:200]


def job_kinds(job: PurgeJob) -> list[ProjectData]:
    known = kinds_by_name()
    names = job.kinds or list(known)
    return [known[name] for name in names if name in known]


def _claim() -> PurgeJob | None:
    with transaction.atomic():
        job = (
            PurgeJob.objects.select_for_update(skip_locked=True)
            .filter(status__in=[PurgeStatus.PENDING, PurgeStatus.RUNNING])
            .order_by("created_at", "id")
            .first()
        )
        if job is None:
            return None
        if job.status == PurgeStatus.PENDING:
            job.status = PurgeStatus.RUNNING
            job.started_at = timezone.now()
            job.save(update_fields=["status", "started_at"])
    return PurgeJob.objects.select_related("project__organization").get(pk=job.pk)


def process_purges(max_batches: int = PURGE_BATCHES_PER_RUN) -> PurgeJob | None:
    """Advance the oldest pending/running purge by up to `max_batches` batches. Returns the job worked on."""
    job = _claim()
    if job is None:
        return None
    counts = dict(job.counts or {})
    batches = 0
    try:
        for kind in job_kinds(job):
            queryset = purge_queryset(job, kind)
            if queryset is None:
                continue
            while True:
                if batches >= max_batches:
                    job.counts = counts
                    job.save(update_fields=["counts"])
                    return job
                deleted, issues = _delete_batch(queryset, kind)
                if deleted:
                    batches += 1
                    counts[kind.name] = counts.get(kind.name, 0) + deleted
                    removed = refresh_issues(issues)
                    if removed:
                        counts["issues"] = counts.get("issues", 0) + removed
                if deleted < DELETE_BATCH:
                    break
    except Exception as exc:
        logger.exception("purge job %s failed", job.pk)
        job.counts = counts
        job.status = PurgeStatus.FAILED
        job.error = f"{type(exc).__name__}: {str(exc)[:300]}"
        job.finished_at = timezone.now()
        job.save(update_fields=["counts", "status", "error", "finished_at"])
        return job
    job.counts = counts
    job.status = PurgeStatus.DONE
    job.finished_at = timezone.now()
    update_fields = ["counts", "status", "finished_at"]
    if job.erase_user:
        job.user_id = mask(job.user_id)
        update_fields.append("user_id")
    job.save(update_fields=update_fields)
    _audit_done(job)
    logger.info("purge job %s done: %s", job.pk, counts)
    return job


def mask(value: str) -> str:
    """Keep a hint of the erased user id without storing it (shown in the job list)."""
    if len(value) <= 2:
        return "…"
    return f"{value[:2]}…"


def _audit_done(job: PurgeJob) -> None:
    from access import audit

    try:
        audit.log(
            None,
            job.project.organization,
            "privacy.purge_done",
            target=job.project,
            data={"job": job.pk, "counts": job.counts},
        )
    except Exception:
        logger.exception("could not audit-log purge job %s", job.pk)


def purge_job() -> None:
    process_purges()
