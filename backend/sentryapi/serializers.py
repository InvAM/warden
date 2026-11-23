"""Sentry API v0 response shapes (the subset sentry-cli and common scripts read)."""

from django.conf import settings

from issues.models import Issue
from orgs.models import Organization, Project
from releases.models import Commit, Deploy, Release
from releases.stats import ReleaseStats
from symbols.models import DebugFile, ReleaseFile
from warden.api import iso


def organization_v0(org: Organization) -> dict:
    return {
        "id": str(org.pk),
        "slug": org.slug,
        "name": org.name,
        "dateCreated": iso(org.created_at),
        "isEarlyAdopter": False,
        "require2FA": False,
        "requireEmailVerification": False,
        "status": {"id": "active", "name": "active"},
        "features": [],
        "links": {"organizationUrl": settings.WARDEN_PUBLIC_URL, "regionUrl": settings.WARDEN_PUBLIC_URL},
    }


def project_v0(project: Project) -> dict:
    return {
        "id": str(project.pk),
        "slug": project.slug,
        "name": project.name,
        "platform": project.platform,
        "dateCreated": iso(project.created_at),
        "isMember": True,
        "hasAccess": True,
        "status": "active",
        "team": None,
        "teams": [],
        "organization": {"id": str(project.organization_id), "slug": project.organization.slug},
    }


def commit_v0(commit: Commit | None) -> dict | None:
    if commit is None:
        return None
    return {
        "id": commit.key,
        "message": commit.message or None,
        "dateCreated": iso(commit.date_added),
        "author": {"name": commit.author_name, "email": commit.author_email} if commit.author_email else None,
        "repository": {"id": str(commit.repository_id), "name": commit.repository.name},
    }


def deploy_v0(deploy: Deploy | None) -> dict | None:
    if deploy is None:
        return None
    return {
        "id": str(deploy.pk),
        "environment": deploy.environment,
        "name": deploy.name or None,
        "url": deploy.url or None,
        "dateStarted": iso(deploy.date_started),
        "dateFinished": iso(deploy.date_finished),
    }


def release_v0(release: Release, stats: ReleaseStats, projects: list[Project]) -> dict:
    package, _, rest = release.version.partition("@")
    return {
        "id": release.pk,
        "version": release.version,
        "shortVersion": release.version,
        "status": release.status,
        "ref": release.ref or None,
        "url": release.url or None,
        "dateCreated": iso(release.date_created),
        "dateStarted": iso(release.date_started),
        "dateReleased": iso(release.date_released),
        "data": {},
        "newGroups": stats.new_groups,
        "owner": None,
        "commitCount": stats.commit_count,
        "lastCommit": commit_v0(stats.last_commit),
        "deployCount": stats.deploy_count,
        "lastDeploy": deploy_v0(stats.last_deploy),
        "authors": stats.authors,
        "firstEvent": iso(stats.first_event),
        "lastEvent": iso(stats.last_event),
        "versionInfo": {
            "package": package if rest else None,
            "version": {"raw": rest or release.version},
            "description": release.version,
            "buildHash": None,
        },
        "projects": [
            {
                "id": p.pk,
                "slug": p.slug,
                "name": p.name,
                "platform": p.platform,
                "platforms": [p.platform],
                "newGroups": stats.project_new_groups.get(p.pk, 0),
                "hasHealthData": False,
            }
            for p in projects
        ],
    }


def release_file_v0(release_file: ReleaseFile) -> dict:
    return {
        "id": str(release_file.pk),
        "name": release_file.name,
        "dist": release_file.dist or None,
        "headers": release_file.headers or {},
        "size": release_file.file.size,
        "sha1": release_file.file.checksum,
        "dateCreated": iso(release_file.created_at),
    }


def dif_v0(debug_file: DebugFile) -> dict:
    return {
        "id": str(debug_file.pk),
        "uuid": debug_file.debug_id[:36],
        "debugId": debug_file.debug_id,
        "codeId": debug_file.code_id or None,
        "cpuName": debug_file.cpu_name or "any",
        "objectName": debug_file.object_name,
        "symbolType": debug_file.kind,
        "headers": {"Content-Type": "application/octet-stream"},
        "size": debug_file.file.size,
        "sha1": debug_file.file.checksum,
        "dateCreated": iso(debug_file.created_at),
        "data": {"features": list(debug_file.features or [])},
    }


def issue_v0(issue: Issue, project: Project) -> dict:
    return {
        "id": str(issue.pk),
        "shortId": issue.short_id_display,
        "title": issue.title,
        "culprit": issue.culprit,
        "level": issue.level,
        "status": issue.status,
        "count": str(issue.times_seen),
        "firstSeen": iso(issue.first_seen),
        "lastSeen": iso(issue.last_seen),
        "permalink": f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/issues/{issue.pk}",
        "project": {"id": str(project.pk), "slug": project.slug, "name": project.name},
        "metadata": issue.metadata or {},
        "platform": issue.platform,
    }
