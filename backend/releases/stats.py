"""Bulk statistics for release lists (a fixed number of queries per page)."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from django.db.models import Count, Max, Min, Sum

from issues.models import Event, Issue
from symbols.models import ArtifactBundle, ReleaseFile

from .models import Deploy, Release, ReleaseCommit, ReleaseRegression


@dataclass
class ReleaseStats:
    new_groups: int = 0
    regressions: int = 0
    event_count: int = 0
    first_event: datetime | None = None
    last_event: datetime | None = None
    commit_count: int = 0
    last_commit: object | None = None
    deploy_count: int = 0
    last_deploy: Deploy | None = None
    last_deploys: dict[str, Deploy] = field(default_factory=dict)  # environment -> latest deploy
    artifact_count: int = 0
    authors: list[dict] = field(default_factory=list)
    project_new_groups: dict[int, int] = field(default_factory=dict)


def release_stats(releases: list[Release], project_ids: list[int] | None = None) -> dict[int, ReleaseStats]:
    """Stats per release id. `project_ids` restricts issue/event counts (default: each release's projects)."""
    out = {r.pk: ReleaseStats() for r in releases}
    if not releases:
        return out
    by_version = {r.version: r for r in releases}
    versions = list(by_version)
    ids = [r.pk for r in releases]
    if project_ids is None:
        project_ids = list(
            Release.projects.through.objects.filter(release_id__in=ids).values_list("project_id", flat=True).distinct()
        )

    for row in (
        Issue.objects.filter(project_id__in=project_ids, first_release__in=versions)
        .values("first_release", "project_id")
        .annotate(n=Count("id"))
    ):
        stats = out[by_version[row["first_release"]].pk]
        stats.new_groups += row["n"]
        stats.project_new_groups[row["project_id"]] = row["n"]

    for row in (
        ReleaseRegression.objects.filter(project_id__in=project_ids, release__in=versions)
        .values("release")
        .annotate(n=Count("issue_id", distinct=True))
    ):
        out[by_version[row["release"]].pk].regressions = row["n"]

    for row in (
        Event.objects.filter(project_id__in=project_ids, release__in=versions)
        .values("release")
        .annotate(n=Count("id"), first=Min("timestamp"), last=Max("timestamp"))
    ):
        stats = out[by_version[row["release"]].pk]
        stats.event_count, stats.first_event, stats.last_event = row["n"], row["first"], row["last"]

    for row in ReleaseCommit.objects.filter(release_id__in=ids).values("release_id").annotate(n=Count("id")):
        out[row["release_id"]].commit_count = row["n"]
    authors: dict[int, dict[str, dict]] = defaultdict(dict)
    # Last commit and authors come from the 50 newest commits of each release (bounded work per page).
    for rc in (
        ReleaseCommit.objects.filter(release_id__in=ids, order__lt=50)
        .select_related("commit", "commit__repository")
        .order_by("release_id", "order", "id")
    ):
        stats = out[rc.release_id]
        if stats.last_commit is None:
            stats.last_commit = rc.commit
        email = rc.commit.author_email
        if email and email not in authors[rc.release_id] and len(authors[rc.release_id]) < 20:
            authors[rc.release_id][email] = {"name": rc.commit.author_name or email, "email": email}
    for release_id, found in authors.items():
        out[release_id].authors = list(found.values())

    for deploy in Deploy.objects.filter(release_id__in=ids).order_by("-date_finished", "-id"):
        stats = out[deploy.release_id]
        stats.deploy_count += 1
        if stats.last_deploy is None:
            stats.last_deploy = deploy
        stats.last_deploys.setdefault(deploy.environment, deploy)

    org_ids = {r.organization_id for r in releases}
    for row in (
        ArtifactBundle.objects.filter(organization_id__in=org_ids, release__in=versions)
        .values("release")
        .annotate(n=Sum("artifact_count"))
    ):
        out[by_version[row["release"]].pk].artifact_count += row["n"] or 0
    for row in (
        ReleaseFile.objects.filter(organization_id__in=org_ids, release__in=versions)
        .values("release")
        .annotate(n=Count("id"))
    ):
        out[by_version[row["release"]].pk].artifact_count += row["n"]
    return out
