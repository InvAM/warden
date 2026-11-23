"""Move a project to another organization (Pattern admins only).

The project keeps its id, slug (unless a new one is given), DSN keys and every row that hangs from it (issues,
events, transactions, logs, metrics, AI runs, replays, profiles, feedback, monitors, alert rules...): only
`Project.organization` changes. What the old organization owns is handled relation by relation (see
`docs/ACCESS.md`, "Transferir un proyecto"):

- moved with the project: everything keyed by project; saved searches of the project; releases, source maps and
  debug files it uses (copied when the old organization still needs them); its server metrics and incidents;
- detached: teams of the old organization, its repositories and code mappings, links to its integrations;
- people who are not in the new organization (nor Pattern) are unassigned and dropped from recipients,
  bookmarks, subscriptions and personal searches;
- retention below the new organization's minimum is raised to it.

`preview()` runs the same code inside a transaction that is rolled back, so its counts are exactly what
`transfer()` will do (blob copies of source maps are skipped while previewing).
"""

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone

from orgs.models import RESERVED_PROJECT_SLUGS, Organization, Project
from orgs.services import platform_user_ids, recipient_user_ids

logger = logging.getLogger(__name__)

SLUG_HELP = "Usa minúsculas, números y guiones (máximo 50)."


class TransferError(Exception):
    """A transfer that cannot happen; `message` is shown to the user (Spanish)."""

    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class Report:
    moves: list[dict] = field(default_factory=list)
    changes: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def change(self, key: str, label: str, count: int, detail: str = "") -> None:
        if count:
            self.changes.append({"key": key, "label": label, "count": count, "detail": detail})

    def as_dict(self) -> dict:
        return {"moves": self.moves, "changes": self.changes, "warnings": self.warnings}


class _Rollback(Exception):
    pass


# --- entry points -----------------------------------------------------------------------------


def validate(project: Project, target: Organization, new_slug: str | None) -> str:
    """The slug the project will have in `target`; raises TransferError when the move is impossible."""
    if target.pk == project.organization_id:
        raise TransferError("El proyecto ya pertenece a esa organización.", "same_organization")
    slug = (new_slug or project.slug).strip().lower()
    from django.core.validators import validate_slug

    try:
        validate_slug(slug)
    except Exception:
        raise TransferError(f"«{slug}» no es un identificador válido. {SLUG_HELP}", "invalid_slug") from None
    if len(slug) > 50 or slug in RESERVED_PROJECT_SLUGS:
        raise TransferError(f"«{slug}» no se puede usar como identificador. {SLUG_HELP}", "invalid_slug")
    if Project.objects.filter(organization=target, slug=slug).exists():
        raise TransferError(
            f"La organización «{target.name}» ya tiene un proyecto «{slug}». Elige otro identificador.", "slug_taken"
        )
    return slug


def preview(project: Project, target: Organization, new_slug: str | None = None) -> dict:
    slug = validate(project, target, new_slug)
    holder: dict = {}
    try:
        with transaction.atomic():
            holder["report"] = _execute(project, target, slug, actor=None, dry_run=True)
            raise _Rollback
    except _Rollback:
        pass
    project.refresh_from_db()
    return _summary(project, target, slug, holder["report"])


def transfer(project: Project, target: Organization, new_slug: str | None = None, request=None, actor=None) -> dict:
    """Move the project. `request` (web) or `actor` (management command) is who did it, for the audit log."""
    from . import audit

    source = project.organization
    slug = validate(project, target, new_slug)
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project.pk)
        report = _execute(project, target, slug, actor=getattr(request, "user", None) or actor, dry_run=False)
        summary = _summary(project, target, slug, report, source=source)
        data = {
            "project": project.name,
            "from": source.slug,
            "to": target.slug,
            "slug": slug,
            "changes": {c["key"]: c["count"] for c in report.changes},
        }
        audit_kwargs = {} if request is not None else {"actor": actor}
        audit.log(request, source, "project.transfer_out", target=project, data=data, **audit_kwargs)
        audit.log(request, target, "project.transfer_in", target=project, data=data, **audit_kwargs)
        audit.log(request, None, "project.transfer", target=project, data=data, **audit_kwargs)
        transaction.on_commit(lambda: _email_owners(source, target, project, summary))
    return summary


# --- the move ---------------------------------------------------------------------------------


def _execute(project: Project, target: Organization, slug: str, actor, dry_run: bool) -> Report:
    report = Report()
    source = project.organization
    report.moves = _moves(project)
    allowed = recipient_user_ids(target)  # members of the target + Pattern people
    assignable = _assignable_ids(target)

    versions = _project_versions(project)
    _teams(project, report)
    _people(project, allowed, assignable, actor, report)
    _alerts(project, allowed, assignable, report)
    _searches(project, target, allowed, report)
    _integrations(project, source, report)
    file_cache: dict = {}
    _releases(project, source, target, report)
    _symbols(project, source, target, versions, file_cache, dry_run, report)
    _servers(project, target, report)
    _retention(project, target, report)

    project.organization = target
    project.slug = slug
    project.save(update_fields=["organization", "slug"])

    report.warnings.extend(
        [
            "Las apps siguen enviando datos con el mismo DSN: no hay que cambiar nada en el SDK.",
            f"sentry-cli (releases, source maps) debe usar la nueva organización: --org {target.slug} "
            f"--project {slug}, con un token de organización creado en «{target.name}».",
            "Las reglas de alerta conservan sus canales de Slack, Teams, Discord y webhooks: revísalos si eran "
            "de la organización anterior.",
        ]
    )
    return report


def _moves(project: Project) -> list[dict]:
    """What travels with the project unchanged (counts only)."""
    from alerts.models import AlertRule, MetricAlert
    from feedback.models import UserFeedback
    from issues.models import Event, Issue
    from logs.models import LogEntry
    from monitors.models import Monitor, UptimeMonitor
    from orgs.models import ProjectKey
    from performance.models import AgentRun, Transaction
    from profiling.models import Profile
    from replays.models import Replay

    rows = [
        ("keys", "Claves (DSN)", ProjectKey.objects.filter(project=project)),
        ("issues", "Issues", Issue.objects.filter(project=project)),
        ("events", "Eventos", Event.objects.filter(project=project)),
        ("transactions", "Transacciones", Transaction.objects.filter(project=project)),
        ("aiRuns", "Ejecuciones de IA", AgentRun.objects.filter(project=project)),
        ("logs", "Líneas de log", LogEntry.objects.filter(project=project)),
        ("replays", "Grabaciones", Replay.objects.filter(project=project)),
        ("profiles", "Perfiles", Profile.objects.filter(project=project)),
        ("feedback", "Feedback", UserFeedback.objects.filter(project=project)),
        ("monitors", "Crons", Monitor.objects.filter(project=project)),
        ("uptime", "Monitores de uptime", UptimeMonitor.objects.filter(project=project)),
        ("alertRules", "Reglas de alerta", AlertRule.objects.filter(project=project)),
        ("metricAlerts", "Alertas de métricas", MetricAlert.objects.filter(project=project)),
    ]
    return [{"key": key, "label": label, "count": qs.count()} for key, label, qs in rows]


def _assignable_ids(target: Organization) -> set[int]:
    """Who may stay assigned / own monitors in the target: its members and Pattern admins."""
    members = target.memberships.exclude(expires_at__lte=timezone.now()).values_list("user_id", flat=True)
    return set(members) | platform_user_ids(("admin",))


def _project_versions(project: Project) -> list[str]:
    from releases.models import ReleaseProject

    return list(ReleaseProject.objects.filter(project=project).values_list("release__version", flat=True))


def _teams(project: Project, report: Report) -> None:
    count = project.teams.count()
    project.teams.clear()
    report.change("teams", "Equipos de la organización anterior", count, "El proyecto sale de esos equipos.")


def _people(project: Project, allowed: set[int], assignable: set[int], actor, report: Report) -> None:
    from issues.models import Issue, IssueBookmark, IssueSubscription
    from issues.workflow import assign

    unassigned = 0
    for issue in Issue.objects.filter(project=project, assigned_to__isnull=False).exclude(assigned_to__in=assignable):
        assign(issue, None, actor)
        unassigned += 1
    report.change(
        "assignees",
        "Issues desasignados",
        unassigned,
        "Estaban asignados a personas que no son de la nueva organización; el historial lo conserva.",
    )
    bookmarks = IssueBookmark.objects.filter(issue__project=project).exclude(user__in=allowed)
    report.change(
        "bookmarks", "Favoritos quitados", bookmarks.count(), "De personas que no son de la nueva organización."
    )
    bookmarks.delete()
    subscriptions = IssueSubscription.objects.filter(issue__project=project).exclude(user__in=allowed)
    report.change(
        "subscriptions", "Suscripciones quitadas", subscriptions.count(), "Ya no les llegarán correos de esos issues."
    )
    subscriptions.delete()


def _filter_actions(actions: list, allowed: set[int]) -> tuple[list, int, int]:
    """Drop users not in the target from `email/members` actions. Returns (actions, people dropped, actions
    dropped because nobody was left)."""
    out, people, emptied = [], 0, 0
    for action in actions or []:
        if isinstance(action, dict) and action.get("type") == "email" and action.get("target") == "members":
            ids = [i for i in action.get("userIds") or [] if i in allowed]
            people += len(action.get("userIds") or []) - len(ids)
            if not ids:
                emptied += 1
                continue
            action = {**action, "userIds": ids}
        out.append(action)
    return out, people, emptied


def _alerts(project: Project, allowed: set[int], assignable: set[int], report: Report) -> None:
    from alerts.models import AlertRule, MetricAlert
    from monitors.models import Monitor, UptimeMonitor

    people = emptied = 0
    for model in (AlertRule, MetricAlert):
        for rule in model.objects.filter(project=project):
            actions, dropped, gone = _filter_actions(rule.actions, allowed)
            if dropped or gone:
                rule.actions = actions
                rule.save(update_fields=["actions"])
                people += dropped
                emptied += gone
    for model in (Monitor, UptimeMonitor):
        for monitor in model.objects.filter(project=project):
            ids = [i for i in monitor.notify_user_ids or [] if i in allowed]
            dropped = len(monitor.notify_user_ids or []) - len(ids)
            if dropped:
                monitor.notify_user_ids = ids
                monitor.save(update_fields=["notify_user_ids"])
                people += dropped
    owners = Monitor.objects.filter(project=project, owner__isnull=False).exclude(owner__in=assignable)
    report.change(
        "monitorOwners", "Crons sin responsable", owners.count(), "Su responsable no es de la nueva organización."
    )
    owners.update(owner=None)
    report.change(
        "recipients",
        "Destinatarios quitados de alertas y monitores",
        people,
        "Personas que no son de la nueva organización.",
    )
    report.change(
        "emptyActions",
        "Avisos por correo quitados",
        emptied,
        "Se quedaron sin destinatarios; agrega otros en la regla.",
    )


def _searches(project: Project, target: Organization, allowed: set[int], report: Report) -> None:
    from issues.models import PinnedSearch, RecentSearch, SavedSearch, SearchVisibility

    private = SavedSearch.objects.filter(project=project, visibility=SearchVisibility.OWNER).exclude(owner__in=allowed)
    dropped = private.count()
    private.delete()
    moved = SavedSearch.objects.filter(project=project).update(organization=target)
    report.change("savedSearches", "Búsquedas guardadas del proyecto", moved, "Pasan a la nueva organización.")
    personal = 0
    for model in (PinnedSearch, RecentSearch):
        rows = model.objects.filter(project=project).exclude(user__in=allowed)
        personal += rows.count()
        rows.delete()
    report.change(
        "personalSearches",
        "Búsquedas personales quitadas",
        dropped + personal,
        "De personas que no son de la nueva organización.",
    )


def _integrations(project: Project, source: Organization, report: Report) -> None:
    from integrations.models import CodeMapping, ExternalIssue, Repository

    repos = Repository.objects.filter(organization=source, projects=project)
    count = repos.count()
    for repo in repos:
        repo.projects.remove(project)
    report.change(
        "repositories", "Repositorios desvinculados", count, "Eran de las integraciones de la organización anterior."
    )
    mappings = CodeMapping.objects.filter(project=project)
    report.change(
        "codeMappings",
        "Mapeos de código quitados",
        mappings.count(),
        "Configúralos de nuevo con un repositorio de la nueva organización.",
    )
    mappings.delete()
    links = ExternalIssue.objects.filter(issue__project=project, integration__organization=source)
    report.change(
        "externalIssues",
        "Enlaces a GitHub / Jira quitados",
        links.count(),
        "Usaban una integración de la organización anterior; los issues externos siguen existiendo.",
    )
    links.delete()


# --- releases (organization-level, shared by projects) ----------------------------------------


def _releases(project: Project, source: Organization, target: Organization, report: Report) -> None:
    from releases.models import Deploy, Release, ReleaseProject, ResolveInNextRelease

    repo_map: dict = {}
    commit_map: dict = {}
    moved = copied = 0
    for link in ReleaseProject.objects.filter(project=project).select_related("release"):
        old = link.release
        shared = ReleaseProject.objects.filter(release=old).exclude(project=project).exists()
        existing = Release.objects.filter(organization=target, version=old.version).first()
        if not shared and existing is None:
            old.organization = target
            old.save(update_fields=["organization"])
            _remap_commits(old, old, target, repo_map, commit_map)
            moved += 1
            continue
        new = existing
        if new is None:
            new = Release.objects.create(
                organization=target,
                version=old.version,
                ref=old.ref,
                url=old.url,
                status=old.status,
                date_created=old.date_created,
                date_started=old.date_started,
                date_released=old.date_released,
                created_by=old.created_by,
            )
        # Deploys and commits reach the target's release in both cases: a fresh copy, or a release of the same
        # version the target already had (otherwise deleting the old one below would lose them).
        if shared:
            for deploy in Deploy.objects.filter(release=old):
                Deploy.objects.create(
                    release=new,
                    environment=deploy.environment,
                    name=deploy.name,
                    url=deploy.url,
                    date_started=deploy.date_started,
                    date_finished=deploy.date_finished,
                )
        else:
            Deploy.objects.filter(release=old).update(release=new)
        _remap_commits(old, new, target, repo_map, commit_map)
        link.release = new
        link.save(update_fields=["release"])
        ResolveInNextRelease.objects.filter(project=project, resolved_in=old).update(resolved_in=new)
        copied += 1
        if not shared:
            old.delete()
    report.change("releasesMoved", "Releases movidos", moved, "Solo los usaba este proyecto.")
    report.change(
        "releasesCopied",
        "Releases copiados",
        copied,
        "Los comparte con otros proyectos de la organización anterior (o la nueva ya tenía esa versión).",
    )


def _remap_commits(old_release, new_release, target, repo_map: dict, commit_map: dict) -> None:
    """Point the release's commits at repositories and commits of the target organization."""
    from releases.models import ReleaseCommit, ReleaseHeadCommit

    copy = old_release.pk != new_release.pk
    for rc in ReleaseCommit.objects.filter(release=old_release).select_related("commit__repository"):
        commit = _target_commit(rc.commit, target, repo_map, commit_map)
        if copy:
            ReleaseCommit.objects.get_or_create(release=new_release, commit=commit, defaults={"order": rc.order})
        elif rc.commit_id != commit.pk:
            rc.commit = commit
            rc.save(update_fields=["commit"])
    for head in ReleaseHeadCommit.objects.filter(release=old_release).select_related("repository", "commit"):
        repo = _target_repo(head.repository, target, repo_map)
        if copy and ReleaseHeadCommit.objects.filter(release=new_release, repository=repo).exists():
            continue  # the target's release already records a head for that repository
        commit = _target_commit(head.commit, target, repo_map, commit_map) if head.commit_id else None
        if copy:
            head.pk = None
            head.release = new_release
        head.repository = repo
        head.commit = commit
        head.save()


def _target_repo(repo, target, repo_map: dict):
    from releases.models import Repository

    if repo.organization_id == target.pk:
        return repo
    if repo.pk not in repo_map:
        repo_map[repo.pk], _ = Repository.objects.get_or_create(
            organization=target, name=repo.name, defaults={"url": repo.url, "provider": repo.provider}
        )
    return repo_map[repo.pk]


def _target_commit(commit, target, repo_map: dict, commit_map: dict):
    from releases.models import Commit, CommitFileChange

    if commit.organization_id == target.pk:
        return commit
    if commit.pk not in commit_map:
        repo = _target_repo(commit.repository, target, repo_map)
        new, created = Commit.objects.get_or_create(
            repository=repo,
            key=commit.key,
            defaults={
                "organization": target,
                "message": commit.message,
                "author_name": commit.author_name,
                "author_email": commit.author_email,
                "date_added": commit.date_added,
            },
        )
        if created:
            CommitFileChange.objects.bulk_create(
                [
                    CommitFileChange(commit=new, filename=fc.filename, type=fc.type)
                    for fc in CommitFileChange.objects.filter(commit=commit)
                ]
            )
        commit_map[commit.pk] = new
    return commit_map[commit.pk]


# --- source maps and debug files --------------------------------------------------------------


def _target_file(stored, target, cache: dict, dry_run: bool, report: Report):
    """The target organization's copy of a stored file (files are content addressed per organization; the bytes
    are copied so the old organization's cleanup never removes them)."""
    from symbols import storage
    from symbols.models import StoredFile

    if stored.organization_id == target.pk:
        return stored
    if stored.pk in cache:
        return cache[stored.pk]
    existing = StoredFile.objects.filter(organization=target, checksum=stored.checksum).first()
    if existing is None:
        key = storage.file_key(target.pk, stored.checksum)
        if not dry_run:
            try:
                if not storage.files_storage().exists(key):
                    storage.save_bytes(key, storage.read_bytes(stored.key))
            except OSError:
                cache.setdefault("_missing", 0)
                cache["_missing"] += 1
        existing = StoredFile.objects.create(organization=target, checksum=stored.checksum, size=stored.size, key=key)
    cache[stored.pk] = existing
    return existing


def _symbols(project, source, target, versions: list[str], cache: dict, dry_run: bool, report: Report) -> None:
    from symbols.models import ArtifactBundle, ArtifactBundleEntry, DebugFile, ReleaseFile

    moved = copied = 0
    for bundle in ArtifactBundle.objects.filter(projects=project).distinct():
        only = set(bundle.projects.values_list("pk", flat=True)) == {project.pk}
        clash = ArtifactBundle.objects.filter(organization=target, checksum=bundle.checksum).first()
        if only and clash is None:
            for entry in bundle.entries.select_related("file"):
                entry.file = _target_file(entry.file, target, cache, dry_run, report)
                entry.save(update_fields=["file"])
            bundle.organization = target
            bundle.save(update_fields=["organization"])
            moved += 1
            continue
        if clash is None:
            clash = ArtifactBundle.objects.create(
                organization=target,
                bundle_id=bundle.bundle_id,
                checksum=bundle.checksum,
                size=bundle.size,
                release=bundle.release,
                dist=bundle.dist,
                artifact_count=bundle.artifact_count,
            )
            ArtifactBundleEntry.objects.bulk_create(
                [
                    ArtifactBundleEntry(
                        bundle=clash,
                        path=e.path,
                        file=_target_file(e.file, target, cache, dry_run, report),
                        url=e.url,
                        debug_id=e.debug_id,
                        file_type=e.file_type,
                        headers=e.headers,
                    )
                    for e in bundle.entries.select_related("file")
                ]
            )
        clash.projects.add(project)
        bundle.projects.remove(project)
        if only:
            bundle.delete()
        copied += 1
    release_files = 0
    for rf in ReleaseFile.objects.filter(organization=source, release__in=versions).select_related("file"):
        _, created = ReleaseFile.objects.get_or_create(
            organization=target,
            release=rf.release,
            dist=rf.dist,
            name=rf.name,
            defaults={"file": _target_file(rf.file, target, cache, dry_run, report), "headers": rf.headers},
        )
        release_files += int(created)
    for debug_file in DebugFile.objects.filter(project=project).select_related("file"):
        new = _target_file(debug_file.file, target, cache, dry_run, report)
        if new.pk != debug_file.file_id:
            debug_file.file = new
            debug_file.save(update_fields=["file"])
    report.change("bundlesMoved", "Paquetes de source maps movidos", moved)
    report.change("bundlesCopied", "Paquetes de source maps copiados", copied, "Los comparte con otros proyectos.")
    report.change("releaseFiles", "Archivos de release copiados", release_files)
    if cache.get("_missing"):
        report.warnings.append(
            f"{cache['_missing']} archivos de símbolos no estaban en el almacenamiento y no se pudieron copiar."
        )


# --- servers ----------------------------------------------------------------------------------


def _servers(project: Project, target: Organization, report: Report) -> None:
    from servers.alerting import ensure_rules
    from servers.models import Host, HostProject, Series, ServerIncident

    links = list(HostProject.objects.filter(project=project).select_related("host"))
    if not links:
        return
    rules = {rule.kind: rule for rule in ensure_rules(target)}
    moved = copied = incidents = 0
    for link in links:
        host = link.host
        exclusive = not HostProject.objects.filter(host=host).exclude(project=project).exists()
        target_host = Host.objects.filter(organization=target, name=host.name).first()
        if exclusive and target_host is None:
            host.organization = target
            host.save(update_fields=["organization"])
            new_host = host
            moved += 1
        else:
            if target_host is None:
                target_host = Host.objects.create(
                    organization=target,
                    name=host.name,
                    hostname=host.hostname,
                    os=host.os,
                    kernel=host.kernel,
                    agent_version=host.agent_version,
                    cpu_count=host.cpu_count,
                    mem_total=host.mem_total,
                    boot_time=host.boot_time,
                    labels=host.labels,
                    first_seen=host.first_seen,
                    last_seen=host.last_seen,
                    current=host.current,
                    current_at=host.current_at,
                )
                copied += 1
            new_host = target_host
            link.host = target_host
            link.save(update_fields=["host"])
            Series.objects.filter(host=host, project=project).update(host=target_host)
            if exclusive:
                # The whole machine served only this project: its machine-wide series follow it too.
                for series in Series.objects.filter(host=host, project__isnull=True):
                    taken = Series.objects.filter(
                        host=target_host, project__isnull=True, metric=series.metric, target=series.target
                    ).exists()
                    if not taken:
                        series.host = target_host
                        series.save(update_fields=["host"])
        # A machine that served only this project takes all its incidents along; a shared one only the project's.
        moving = ServerIncident.objects.filter(host=host)
        if not exclusive:
            moving = moving.filter(project=project)
        for incident in moving.select_related("rule"):
            incident.organization = target
            incident.rule = rules.get(incident.rule.kind, incident.rule)
            incident.host = new_host
            incident.save(update_fields=["organization", "rule", "host"])
            incidents += 1
        if exclusive and new_host.pk != host.pk:
            host.delete()  # merged into the target's host of the same name
    report.change("hostsMoved", "Servidores movidos", moved, "Solo los usaba este proyecto.")
    report.change(
        "hostsShared",
        "Servidores compartidos",
        copied,
        "La nueva organización ve las métricas del proyecto; las del equipo completo quedan en la anterior.",
    )
    report.change("serverIncidents", "Incidentes de servidor movidos", incidents)


def _retention(project: Project, target: Organization, report: Report) -> None:
    from logs.models import LogSettings
    from privacy.models import PrivacySettings

    minimum = target.min_retention_days
    if minimum is None:
        return
    raised = 0
    for model in (PrivacySettings, LogSettings):
        raised += model.objects.filter(project=project, retention_days__lt=minimum).update(retention_days=minimum)
    report.change(
        "retention",
        "Retención subida al mínimo",
        raised,
        f"La nueva organización exige al menos {minimum} días.",
    )


# --- summary and email ------------------------------------------------------------------------


def _summary(project: Project, target: Organization, slug: str, report: Report, source=None) -> dict:
    source = source or project.organization
    return {
        "project": {"id": project.pk, "name": project.name, "slug": slug},
        "from": {"slug": source.slug, "name": source.name},
        "to": {"slug": target.slug, "name": target.name},
        **report.as_dict(),
    }


def _email_owners(source: Organization, target: Organization, project: Project, summary: dict) -> None:
    from orgs.views import client_owners

    url = settings.WARDEN_PUBLIC_URL.rstrip("/")
    for organization, sentence in (
        (source, f"El proyecto «{project.name}» pasó de «{source.name}» a «{target.name}». Ya no aparece aquí."),
        (target, f"El proyecto «{project.name}» llegó a «{target.name}» desde «{source.name}», con todos sus datos."),
    ):
        emails = sorted({m.user.email for m in client_owners(organization).select_related("user") if m.user.email})
        if not emails:
            continue
        body = (
            f"{sentence}\n\nLo hizo Pattern (administrador de la plataforma). Las apps siguen enviando datos con el "
            f"mismo DSN.\n\n{url}/{target.slug}/{summary['project']['slug']}\n"
        )
        try:
            EmailMessage(
                f"Warden: proyecto «{project.name}» transferido", body, settings.DEFAULT_FROM_EMAIL, emails
            ).send()
        except Exception:  # noqa: BLE001 - the transfer already happened; the audit log has it
            logger.exception("transfer email to %s failed", organization.slug)
