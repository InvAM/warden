"""Prefilled title/body for external issues created from a Warden issue."""

from django.conf import settings

from issues.models import Event, Issue
from issues.views import short_id

from .codemapping import ordered_mappings, resolve_frame

MAX_FRAMES = 10
MAX_TAGS = 12


def issue_link(issue: Issue) -> str:
    project = issue.project
    return f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/issues/{issue.pk}"


def _frames(event: Event | None) -> list[dict]:
    if event is None:
        return []
    values = ((event.data or {}).get("exception") or {}).get("values") or []
    if not values:
        return []
    frames = ((values[-1].get("stacktrace") or {}).get("frames")) or []
    in_app = [f for f in frames if f.get("in_app")]
    return list(reversed(in_app or frames))[:MAX_FRAMES]  # newest first


def _frame_label(frame: dict) -> str:
    location = frame.get("filename") or frame.get("abs_path") or frame.get("module") or "?"
    text = location
    if frame.get("function"):
        text += f" en {frame['function']}"
    if frame.get("lineno"):
        text += f" (línea {frame['lineno']})"
    return text


def _date(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else "—"


def build_prefill(issue: Issue, provider: str) -> dict:
    """`{title, body}`: Markdown for GitHub, plain text with ``` blocks for Jira (converted to ADF)."""
    project = issue.project
    markdown = provider == "github"
    bold = (lambda s: f"**{s}**") if markdown else (lambda s: s)
    code = (lambda s: f"`{s}`") if markdown else (lambda s: s)
    event = Event.objects.filter(issue=issue).order_by("-timestamp", "-id").first()
    meta = issue.metadata or {}
    sid = short_id(issue, project)

    lines = [f"Issue de Warden: [{sid}]({issue_link(issue)}) · proyecto {project.name}", ""]
    if meta.get("type"):
        lines.append(f"{bold(meta['type'])}: {meta.get('value') or ''}".rstrip(": "))
    else:
        lines.append(bold(issue.title))
    if issue.culprit:
        lines.append(f"{bold('Culprit:')} {code(issue.culprit)}")
    lines.append(
        f"{bold('Eventos:')} {issue.times_seen} · {bold('Primera vez:')} {_date(issue.first_seen)}"
        f" · {bold('Última vez:')} {_date(issue.last_seen)}"
    )
    if issue.last_release:
        lines.append(f"{bold('Release:')} {code(issue.last_release)}")
    if event is not None and event.environment:
        lines.append(f"{bold('Entorno:')} {code(event.environment)}")

    frames = _frames(event)
    if frames:
        lines += ["", bold("Stack trace (más reciente primero):")]
        if markdown:
            mappings = ordered_mappings(project)
            for frame in frames:
                link = resolve_frame(mappings, frame)
                suffix = f" — [ver código]({link['url']})" if link else ""
                lines.append(f"- {code(_frame_label(frame))}{suffix}")
        else:
            lines += ["```", *(_frame_label(f) for f in frames), "```"]

    tags = [pair for pair in (event.tags if event is not None else []) or [] if isinstance(pair, list)][:MAX_TAGS]
    if tags:
        lines += ["", bold("Etiquetas:")]
        lines += [f"- {k}: {code(v)}" if markdown else f"- {k}: {v}" for k, v in tags]
    return {"title": issue.title[:255], "body": "\n".join(lines)}
