"""Web API (session auth) for the Releases UI, suspect commits and "resolve in next release"."""

from django.db.models import Max, Q
from django.utils import timezone
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from issues.models import Issue
from issues.views import short_id
from orgs.models import Project, Role
from symbols.models import ArtifactBundle, ReleaseFile
from warden.api import get_membership, get_project, iso, no_content, paginate, sees_all_projects, visible_projects

from .models import (
    Deploy,
    Release,
    ReleaseCommit,
    ReleaseHeadCommit,
    ReleaseProject,
    ReleaseRegression,
    ResolveInNextRelease,
)
from .services import ensure_release_for_event, forget_known_releases, latest_release
from .stats import ReleaseStats, release_stats
from .suspects import suspect_commits


def _user(user) -> dict | None:
    return {"id": user.pk, "email": user.email, "name": user.display_name} if user else None


def commit_dict(commit, files=None) -> dict:
    data = {
        "id": commit.key,
        "shortId": commit.key[:7],
        "message": commit.message,
        "authorName": commit.author_name,
        "authorEmail": commit.author_email,
        "timestamp": iso(commit.date_added),
        "repository": commit.repository.name,
    }
    if files is not None:
        data["files"] = [{"filename": f.filename, "type": f.type} for f in files]
    return data


def deploy_dict(deploy: Deploy) -> dict:
    return {
        "id": deploy.pk,
        "environment": deploy.environment,
        "name": deploy.name or None,
        "url": deploy.url or None,
        "dateStarted": iso(deploy.date_started),
        "dateFinished": iso(deploy.date_finished),
    }


def release_summary(release: Release, stats: ReleaseStats, projects: list[Project]) -> dict:
    return {
        "version": release.version,
        "status": release.status,
        "ref": release.ref or None,
        "url": release.url or None,
        "dateCreated": iso(release.date_created),
        "dateReleased": iso(release.date_released),
        "projects": [{"slug": p.slug, "name": p.name, "platform": p.platform} for p in projects],
        "newIssues": stats.new_groups,
        "regressions": stats.regressions,
        "eventCount": stats.event_count,
        "firstEvent": iso(stats.first_event),
        "lastEvent": iso(stats.last_event),
        "commitCount": stats.commit_count,
        "lastCommit": commit_dict(stats.last_commit) if stats.last_commit else None,
        "authors": stats.authors,
        "deployCount": stats.deploy_count,
        "lastDeploys": [deploy_dict(d) for d in sorted(stats.last_deploys.values(), key=lambda d: d.environment)],
        "artifactCount": stats.artifact_count,
    }


def _projects_of(releases, visible: list[int] | None = None) -> dict[int, list[Project]]:
    rows = ReleaseProject.objects.filter(release__in=releases)
    if visible is not None:
        rows = rows.filter(project_id__in=visible)
    out: dict[int, list[Project]] = {}
    for rp in rows.select_related("project").order_by("project__slug"):
        out.setdefault(rp.release_id, []).append(rp.project)
    return out


class Scope:
    """What the caller may see: the optional `?project=` filter and the visible projects (teams / open membership).

    `visible` is None when the member sees every project of the organization.
    """

    def __init__(self, request, membership):
        self.organization = membership.organization
        self.visible: list[int] | None = (
            None if sees_all_projects(membership) else list(visible_projects(membership).values_list("pk", flat=True))
        )
        self.project: Project | None = None
        slug = request.query_params.get("project")
        if slug:
            self.project = Project.objects.filter(organization=self.organization, slug=slug).first()
            if self.project is None or (self.visible is not None and self.project.pk not in self.visible):
                raise exceptions.NotFound("Proyecto no encontrado.")

    def stats_projects(self) -> list[int] | None:
        """Projects counted in issue/event stats (None = each release's own projects)."""
        if self.project is not None:
            return [self.project.pk]
        return self.visible

    def releases(self):
        qs = Release.objects.filter(organization=self.organization)
        if self.project is not None:
            return qs.filter(release_projects__project=self.project)
        if self.visible is not None:
            return qs.filter(release_projects__project_id__in=self.visible).distinct()
        return qs

    def release(self, version: str) -> Release:
        release = self.releases().filter(version=version).first()
        if release is None:
            raise exceptions.NotFound("Release no encontrado.")
        return release

    def issue_projects(self, release: Release) -> list[int]:
        if self.project is not None:
            return [self.project.pk]
        ids = list(release.release_projects.values_list("project_id", flat=True))
        return ids if self.visible is None else [pk for pk in ids if pk in self.visible]


def _scope(request, org: str, min_role: str = Role.MEMBER) -> Scope:
    return Scope(request, get_membership(request, org, min_role))


class ReleaseListView(APIView):
    def get(self, request, org):
        scope = _scope(request, org)
        releases = scope.releases()
        query = (request.query_params.get("query") or "").strip()
        if query:
            releases = releases.filter(version__icontains=query)
        total = releases.count()
        page, limit, offset, pages = paginate(request, total)
        rows = list(releases.order_by("-date_created", "-id")[offset : offset + limit])
        stats = release_stats(rows, scope.stats_projects())
        projects = _projects_of(rows, scope.visible)
        return Response(
            {
                "results": [release_summary(r, stats[r.pk], projects.get(r.pk, [])) for r in rows],
                "total": total,
                "page": page,
                "pages": pages,
            }
        )


class ReleaseDetailView(APIView):
    def get(self, request, org, version):
        scope = _scope(request, org)
        release = scope.release(version)
        stats = release_stats([release], scope.stats_projects())[release.pk]
        data = release_summary(release, stats, _projects_of([release], scope.visible).get(release.pk, []))
        heads = ReleaseHeadCommit.objects.filter(release=release).select_related("repository", "commit")
        data.update(
            {
                "dateStarted": iso(release.date_started),
                "createdBy": _user(release.created_by),
                "headCommits": [
                    {
                        "repository": h.repository.name,
                        "commit": h.commit.key,
                        "previousCommit": h.previous_commit or None,
                    }
                    for h in heads
                ],
            }
        )
        return Response(data)

    def delete(self, request, org, version):
        _scope(request, org, Role.ADMIN).release(version).delete()
        forget_known_releases()  # events may create it again
        return no_content()


class ReleaseCommitsView(APIView):
    def get(self, request, org, version):
        release = _scope(request, org).release(version)
        qs = ReleaseCommit.objects.filter(release=release)
        total = qs.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50)
        rows = (
            qs.select_related("commit", "commit__repository")
            .prefetch_related("commit__file_changes")
            .order_by("order", "id")[offset : offset + limit]
        )
        return Response(
            {
                "results": [commit_dict(rc.commit, list(rc.commit.file_changes.all())) for rc in rows],
                "total": total,
                "page": page,
                "pages": pages,
            }
        )


class ReleaseDeploysView(APIView):
    def get(self, request, org, version):
        release = _scope(request, org).release(version)
        return Response([deploy_dict(d) for d in release.deploys.order_by("-date_finished", "-id")[:200]])


class ReleaseArtifactsView(APIView):
    def get(self, request, org, version):
        scope = _scope(request, org)
        organization = scope.organization
        release = scope.release(version)
        bundles = (
            ArtifactBundle.objects.filter(organization=organization, release=release.version)
            .prefetch_related("entries__file", "projects")
            .order_by("-date_uploaded")[:50]
        )
        files = ReleaseFile.objects.filter(organization=organization, release=release.version).select_related("file")
        return Response(
            {
                "bundles": [bundle_dict(b) for b in bundles],
                "releaseFiles": [
                    {
                        "id": f.pk,
                        "name": f.name,
                        "dist": f.dist or None,
                        "size": f.file.size,
                        "sha1": f.file.checksum,
                        "dateCreated": iso(f.created_at),
                    }
                    for f in files.order_by("name")[:500]
                ],
            }
        )


def bundle_dict(bundle: ArtifactBundle, with_files: bool = True) -> dict:
    data = {
        "id": bundle.pk,
        "bundleId": bundle.bundle_id or None,
        "checksum": bundle.checksum,
        "release": bundle.release or None,
        "dist": bundle.dist or None,
        "size": bundle.size,
        "artifactCount": bundle.artifact_count,
        "dateUploaded": iso(bundle.date_uploaded),
        "projects": [p.slug for p in bundle.projects.all()],
    }
    if with_files:
        data["files"] = [
            {"url": e.url or e.path, "type": e.file_type or None, "debugId": e.debug_id or None, "size": e.file.size}
            for e in bundle.entries.all()
        ][:500]
    return data


class ReleaseIssuesView(APIView):
    """Issues first seen in this release (`?kind=new`, default) or that regressed with it (`?kind=regressed`)."""

    def get(self, request, org, version):
        scope = _scope(request, org)
        release = scope.release(version)
        project_ids = scope.issue_projects(release)
        kind = request.query_params.get("kind") or "new"
        regressed_at: dict[int, object] = {}
        if kind == "regressed":
            for row in (
                ReleaseRegression.objects.filter(project_id__in=project_ids, release=release.version)
                .values("issue_id")
                .annotate(last=Max("created_at"))
            ):
                regressed_at[row["issue_id"]] = row["last"]
            issues = Issue.objects.filter(pk__in=list(regressed_at))
        elif kind == "new":
            issues = Issue.objects.filter(project_id__in=project_ids, first_release=release.version)
        else:
            raise exceptions.ValidationError({"detail": "`kind` debe ser new o regressed."})
        issues = issues.select_related("project").order_by("-times_seen", "-last_seen")[:100]
        return Response(
            [
                {
                    "id": i.pk,
                    "shortId": short_id(i, i.project),
                    "title": i.title,
                    "culprit": i.culprit,
                    "level": i.level,
                    "status": i.status,
                    "count": i.times_seen,
                    "firstSeen": iso(i.first_seen),
                    "lastSeen": iso(i.last_seen),
                    "firstRelease": i.first_release or None,
                    "regressedAt": iso(regressed_at.get(i.pk)),
                    "project": i.project.slug,
                }
                for i in issues
            ]
        )


# --- issue panels / actions -------------------------------------------------------------------


def _issue(project, issue_id) -> Issue:
    issue = Issue.objects.filter(project=project, pk=issue_id).select_related("project").first()
    if issue is None:
        raise exceptions.NotFound("Issue no encontrado.")
    return issue


class SuspectCommitsView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        result = suspect_commits(_issue(project_obj, issue_id))
        for commit in result["commits"]:
            commit["timestamp"] = iso(commit["timestamp"])
        return Response(result)


def resolve_next_dict(item: ResolveInNextRelease | None) -> dict:
    if item is None:
        return {
            "pending": False,
            "currentRelease": None,
            "createdAt": None,
            "createdBy": None,
            "resolvedIn": None,
            "resolvedAt": None,
        }
    return {
        "pending": item.resolved_at is None,
        "currentRelease": item.current_release or None,
        "createdAt": iso(item.created_at),
        "createdBy": _user(item.created_by),
        "resolvedIn": item.resolved_in.version if item.resolved_in else None,
        "resolvedAt": iso(item.resolved_at),
    }


class ResolveInNextReleaseView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _issue(project_obj, issue_id)
        item = ResolveInNextRelease.objects.filter(issue=issue).select_related("resolved_in", "created_by").first()
        return Response(resolve_next_dict(item))

    def post(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _issue(project_obj, issue_id)
        # Releases seen in events before this feature existed may lack a Release row: make sure the issue's
        # latest release is known, so only a really newer release resolves the issue.
        if issue.last_release:
            ensure_release_for_event(project_obj, issue.last_release)
        current = latest_release(project_obj)
        item, _ = ResolveInNextRelease.objects.update_or_create(
            issue=issue,
            defaults={
                "project": project_obj,
                "current_release": current.version if current else "",
                "created_by": request.user,
                "created_at": timezone.now(),
                "resolved_in": None,
                "resolved_at": None,
            },
        )
        return Response(resolve_next_dict(item), status=status.HTTP_201_CREATED)

    def delete(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _issue(project_obj, issue_id)
        ResolveInNextRelease.objects.filter(issue=issue, resolved_at__isnull=True).delete()
        return no_content()


class ProjectArtifactBundlesView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        qs = ArtifactBundle.objects.filter(organization_id=project_obj.organization_id, projects=project_obj)
        query = (request.query_params.get("query") or "").strip()
        if query:
            qs = qs.filter(Q(release__icontains=query) | Q(entries__debug_id=query.lower())).distinct()
        total = qs.count()
        page, limit, offset, pages = paginate(request, total)
        rows = qs.prefetch_related("projects").order_by("-date_uploaded", "-id")[offset : offset + limit]
        return Response(
            {"results": [bundle_dict(b, with_files=False) for b in rows], "total": total, "page": page, "pages": pages}
        )


class ProjectArtifactBundleDetailView(APIView):
    def get(self, request, org, project, bundle_id):
        _, project_obj = get_project(request, org, project)
        bundle = (
            ArtifactBundle.objects.filter(
                organization_id=project_obj.organization_id, projects=project_obj, pk=bundle_id
            )
            .prefetch_related("entries__file", "projects")
            .first()
        )
        if bundle is None:
            raise exceptions.NotFound("Bundle no encontrado.")
        return Response(bundle_dict(bundle))

    def delete(self, request, org, project, bundle_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        deleted, _ = ArtifactBundle.objects.filter(
            organization_id=project_obj.organization_id, projects=project_obj, pk=bundle_id
        ).delete()
        if not deleted:
            raise exceptions.NotFound("Bundle no encontrado.")
        return no_content()
