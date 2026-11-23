"""Token API of the IA page (Warden extension, not part of Sentry's API): `/api/0/projects/{org}/{project}/ai/*`.

For external dashboards (e.g. build-ia's management view) that read AI usage with a personal token carrying
`project:read`. Organization auth tokens (CI) are refused even though `org:ci` implies `project:read`: they are
meant for uploads, not for reading telemetry. Responses are those of the web API (`performance.ai_views`) plus
absolute `webUrl` links to Warden's UI; `ai/usage` returns per-day usage for syncing. Token counts only — prompt
and response content is never stored, so it is never returned.
"""

from django.conf import settings
from rest_framework import exceptions
from rest_framework.response import Response

from performance import ai_views, conf

from .access import get_project, token_projects
from .views import V0View


def project_web_url(project) -> str:
    return f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/ai"


def run_web_url(project, run) -> str | None:
    if not run.trace_id:
        return None
    url = f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/traces/{run.trace_id}"
    return f"{url}?span={run.span_id}" if run.span_id else url


class AiTokenView(V0View):
    def resolve(self, request, org: str, project: str):
        if request.auth.kind != "user":
            raise exceptions.PermissionDenied(
                "Los datos de IA se leen con un token personal con el scope `project:read`; "
                "los tokens de organización (CI) no sirven para esto."
            )
        found = get_project(request, org, project, "project:read")
        return found, token_projects(found.organization)

    def extra(self, project, run=None) -> dict:
        return {"webUrl": run_web_url(project, run) if run is not None else project_web_url(project)}


class AiOverviewTokenView(AiTokenView, ai_views.AiOverviewView):
    pass


class AiRunListTokenView(AiTokenView, ai_views.AiRunListView):
    pass


class AiRunDetailTokenView(AiTokenView, ai_views.AiRunDetailView):
    pass


class AiUsageTokenView(AiTokenView):
    def get(self, request, org, project):
        project, _ = self.resolve(request, org, project)
        start, end = ai_views.usage_range(request)
        environment = (request.query_params.get("environment") or "").strip()
        return Response(
            {
                "project": {"slug": project.slug, "name": project.name, "platform": project.platform},
                "webUrl": project_web_url(project),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "retentionDays": conf.retention_days(),
                "days": ai_views.daily_usage(project, start, end, environment),
            }
        )
