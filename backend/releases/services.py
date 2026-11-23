"""Release bookkeeping shared by the Sentry-compatible API, the web API and the ingestion hook."""

import logging
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from issues.models import Issue, IssueStatus
from orgs.models import Organization, Project

from .models import (
    Commit,
    CommitFileChange,
    Release,
    ReleaseCommit,
    ReleaseHeadCommit,
    ReleaseProject,
    ReleaseRegression,
    Repository,
    ResolveInNextRelease,
)

logger = logging.getLogger("warden.releases")

MAX_COMMITS = 1000
MAX_FILES_PER_COMMIT = 1000


def parse_datetime(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


# --- releases ---------------------------------------------------------------------------------


def link_projects(release: Release, projects) -> list[Project]:
    """Associate projects with a release. Returns the newly linked ones (a "new release" for them)."""
    existing = set(release.release_projects.values_list("project_id", flat=True))
    added = []
    for project in projects:
        if project.pk in existing:
            continue
        try:
            with transaction.atomic():
                ReleaseProject.objects.create(release=release, project=project)
        except IntegrityError:
            continue
        existing.add(project.pk)
        added.append(project)
    for project in added:
        transaction.on_commit(lambda p=project: resolve_pending_for_new_release(release, p))
    return added


def get_or_create_release(
    organization: Organization, version: str, projects=(), *, created_by=None, **fields
) -> tuple[Release, bool]:
    release = Release.objects.filter(organization=organization, version=version).first()
    created = False
    if release is None:
        try:
            with transaction.atomic():
                release = Release.objects.create(
                    organization=organization,
                    version=version,
                    created_by=created_by if getattr(created_by, "pk", None) else None,
                    **{k: v for k, v in fields.items() if v is not None},
                )
                created = True
        except IntegrityError:
            release = Release.objects.get(organization=organization, version=version)
    link_projects(release, projects)
    return release, created


# In-process memo of (project_id, version) pairs already known to exist (avoids a query per event).
_KNOWN: OrderedDict[tuple[int, str], None] = OrderedDict()
_KNOWN_MAX = 5000


def ensure_release_for_event(project: Project, version: str) -> None:
    """Sentry creates releases implicitly when events carry a new `release`; so do we."""
    if not version:
        return
    key = (project.pk, version)
    if key in _KNOWN:
        _KNOWN.move_to_end(key)
        return
    from .models import is_valid_version

    if is_valid_version(version):
        organization = Organization.objects.only("id").get(pk=project.organization_id)
        get_or_create_release(organization, version, [project])
    _KNOWN[key] = None
    while len(_KNOWN) > _KNOWN_MAX:
        _KNOWN.popitem(last=False)


def forget_known_releases() -> None:
    _KNOWN.clear()


def latest_release(project: Project) -> Release | None:
    return Release.objects.filter(release_projects__project=project).order_by("-date_created", "-id").first()


# --- commits ----------------------------------------------------------------------------------


def _repository(organization: Organization, name: str, url: str = "") -> Repository:
    name = (name or "unknown").strip()[:200] or "unknown"
    repo, _ = Repository.objects.get_or_create(
        organization=organization, name=name, defaults={"url": url[:500], "provider": "local"}
    )
    return repo


@transaction.atomic
def set_commits(release: Release, commits: list[dict]) -> int:
    """Replace the release's commits with `commits` (sentry-cli `GitCommit` payloads, newest first)."""
    organization = release.organization
    ReleaseCommit.objects.filter(release=release).delete()
    count = 0
    repos: dict[str, Repository] = {}
    for order, raw in enumerate(commits[:MAX_COMMITS]):
        if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
            continue
        repo_name = str(raw.get("repository") or "unknown")
        repo = repos.get(repo_name) or _repository(organization, repo_name)
        repos[repo_name] = repo
        key = str(raw["id"]).strip()[:64]
        defaults = {
            "organization": organization,
            "message": str(raw.get("message") or "")[:10000],
            "author_name": str(raw.get("author_name") or "")[:200],
            "author_email": str(raw.get("author_email") or "")[:200],
            "date_added": parse_datetime(raw.get("timestamp")),
        }
        commit, created = Commit.objects.get_or_create(repository=repo, key=key, defaults=defaults)
        if not created and (raw.get("message") or raw.get("author_email")):
            for field, value in defaults.items():
                if value:
                    setattr(commit, field, value)
            commit.save()
        patch_set = raw.get("patch_set")
        if isinstance(patch_set, list):
            seen = set()
            changes = []
            for change in patch_set[:MAX_FILES_PER_COMMIT]:
                if not isinstance(change, dict) or not change.get("path"):
                    continue
                path = str(change["path"])[:500]
                if path in seen:
                    continue
                seen.add(path)
                change_type = str(change.get("type") or "M").upper()[:1]
                changes.append(
                    CommitFileChange(commit=commit, filename=path, type=change_type if change_type in "AMD" else "M")
                )
            CommitFileChange.objects.filter(commit=commit).delete()
            CommitFileChange.objects.bulk_create(changes)
        ReleaseCommit.objects.get_or_create(release=release, commit=commit, defaults={"order": order})
        count += 1
    return count


@transaction.atomic
def set_refs(release: Release, refs: list[dict]) -> int:
    """Store head commits (`refs`): Warden has no VCS integration, so only the head sha is recorded."""
    organization = release.organization
    count = 0
    for raw in refs[:100]:
        if not isinstance(raw, dict) or not raw.get("repository") or not raw.get("commit"):
            continue
        repo = _repository(organization, str(raw["repository"]))
        commit, _ = Commit.objects.get_or_create(
            repository=repo, key=str(raw["commit"]).strip()[:64], defaults={"organization": organization}
        )
        ReleaseHeadCommit.objects.update_or_create(
            release=release,
            repository=repo,
            defaults={"commit": commit, "previous_commit": str(raw.get("previousCommit") or "")[:64]},
        )
        if not ReleaseCommit.objects.filter(release=release, commit=commit).exists():
            ReleaseCommit.objects.create(release=release, commit=commit, order=0)
        count += 1
    return count


def last_commit(release: Release) -> Commit | None:
    rc = ReleaseCommit.objects.filter(release=release).select_related("commit").order_by("order", "id").first()
    return rc.commit if rc else None


# --- resolve in next release ------------------------------------------------------------------


def resolve_issue(issue: Issue, user=None) -> None:
    """Mark an issue resolved through the issues workflow (same fields and activity log as the web API)."""
    from issues.workflow import set_status

    set_status(Issue.objects.filter(pk=issue.pk), IssueStatus.RESOLVED, user)
    issue.refresh_from_db(fields=["status", "resolved_at"])


def resolve_pending_for_new_release(release: Release, project: Project) -> int:
    """Resolve the issues of `project` waiting for a release newer than the one current when they were queued."""
    link = ReleaseProject.objects.filter(release=release, project=project).first()
    linked_at = link.created_at if link else timezone.now()
    pending = ResolveInNextRelease.objects.filter(project=project, resolved_at__isnull=True, created_at__lt=linked_at)
    done = 0
    for item in pending.exclude(current_release=release.version).select_related("issue"):
        with transaction.atomic():
            issue = Issue.objects.select_for_update().get(pk=item.issue_id)
            if issue.status != IssueStatus.RESOLVED:
                resolve_issue(issue)
            item.resolved_in = release
            item.resolved_at = timezone.now()
            item.save(update_fields=["resolved_in", "resolved_at"])
        done += 1
    if done:
        logger.info("release %s resolved %d issue(s) in project %s", release.version, done, project.pk)
    return done


# --- retention --------------------------------------------------------------------------------


def cleanup_old_regressions() -> int:
    """Periodic job: regression records follow the events they came from (`EVENT_RETENTION_DAYS`)."""
    cutoff = timezone.now() - timedelta(days=settings.EVENT_RETENTION_DAYS)
    return ReleaseRegression.objects.filter(created_at__lt=cutoff).delete()[0]
