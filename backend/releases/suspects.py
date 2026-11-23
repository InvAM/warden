"""Suspect commits: commits of the issue's release(s) touching files that appear in the issue's in-app frames."""

import re
from urllib.parse import urlsplit

from ingest.grouping import event_frames
from issues.models import Event, Issue

from .models import CommitFileChange, Release, ReleaseCommit

MAX_RECENT_RELEASES = 3
MAX_COMMITS = 5


def normalize_path(path: str | None) -> str:
    """Comparable form of a frame path or a repository path: no scheme/host, `webpack://ns/`, `./`, `~/`, query."""
    if not path:
        return ""
    text = path.replace("\\", "/").split("?", 1)[0].split("#", 1)[0]
    if text.startswith("webpack://"):
        text = text[len("webpack://") :]
        text = text.split("/", 1)[1] if "/" in text else text
    elif re.match(r"^[a-z][a-z0-9+.-]*://", text, re.I):
        text = urlsplit(text).path
    text = re.sub(r"^(~/|\./|/)+", "", text)
    parts = [p for p in text.split("/") if p not in ("", ".")]
    # Drop leading `..` segments (source map paths relative to the bundle).
    while parts and parts[0] == "..":
        parts.pop(0)
    return "/".join(parts)


def match_score(frame_path: str, repo_path: str) -> int:
    """Number of trailing path components in common (0 = no match). Basenames must be equal."""
    a, b = frame_path.split("/"), repo_path.split("/")
    score = 0
    for x, y in zip(reversed(a), reversed(b), strict=False):
        if x != y:
            break
        score += 1
    if score == 0:
        return 0
    # A bare basename match (e.g. `index.js`) is only trusted when one side has no directories.
    if score == 1 and len(a) > 1 and len(b) > 1:
        return 0
    return score


def candidate_releases(issue: Issue) -> list[Release]:
    project = issue.project
    if issue.first_release:
        release = Release.objects.filter(organization_id=project.organization_id, version=issue.first_release).first()
        if release is not None and ReleaseCommit.objects.filter(release=release).exists():
            return [release]
    return list(
        Release.objects.filter(
            release_projects__project=project,
            date_created__lte=issue.first_seen,
            release_commits__isnull=False,
        )
        .distinct()
        .order_by("-date_created", "-id")[:MAX_RECENT_RELEASES]
    )


def suspect_commits(issue: Issue) -> dict:
    event = Event.objects.filter(issue=issue).order_by("-timestamp", "-id").first()
    frames = event_frames(event.data) if event else []
    in_app = [f for f in frames if f.get("in_app")] or frames
    frame_paths: dict[str, list[str]] = {}
    for frame in in_app:
        path = normalize_path(frame.get("abs_path") or frame.get("filename") or frame.get("module"))
        if path:
            frame_paths.setdefault(path, []).append(frame.get("function") or "?")
    releases = candidate_releases(issue)
    if not frame_paths or not releases:
        return {"releases": [r.version for r in releases], "commits": []}
    release_of: dict[int, str] = {}
    commit_ids = []
    for rc in ReleaseCommit.objects.filter(release__in=releases).select_related("release").order_by("order"):
        release_of.setdefault(rc.commit_id, rc.release.version)
        commit_ids.append(rc.commit_id)
    scored: dict[int, dict] = {}
    changes = CommitFileChange.objects.filter(commit_id__in=commit_ids).select_related("commit", "commit__repository")
    for change in changes:
        repo_path = normalize_path(change.filename)
        best, best_path = 0, None
        for frame_path in frame_paths:
            score = match_score(frame_path, repo_path)
            if score > best:
                best, best_path = score, frame_path
        if not best:
            continue
        commit = change.commit
        entry = scored.setdefault(
            commit.pk,
            {
                "id": commit.key,
                "shortId": commit.key[:7],
                "message": commit.message,
                "authorName": commit.author_name,
                "authorEmail": commit.author_email,
                "timestamp": commit.date_added,
                "repository": commit.repository.name,
                "release": release_of.get(commit.pk),
                "score": 0,
                "files": [],
            },
        )
        entry["score"] += best
        entry["files"].append({"filename": change.filename, "type": change.type, "functions": frame_paths[best_path]})
    ordered = sorted(
        scored.values(),
        key=lambda c: (c["score"], c["timestamp"].timestamp() if c["timestamp"] else 0),
        reverse=True,
    )
    return {"releases": [r.version for r in releases], "commits": ordered[:MAX_COMMITS]}
