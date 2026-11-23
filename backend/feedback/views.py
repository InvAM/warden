"""Web API (session auth) for user feedback: list, filter, change status, delete."""

from django.db.models import Count, Q
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.platform import require_platform_admin
from issues.models import Issue
from issues.views import short_id
from orgs.models import Role
from warden.api import bad_request, get_project, iso, no_content, paginate

from .models import FeedbackSource, FeedbackStatus, UserFeedback

STATUS_FILTERS = set(FeedbackStatus.values) | {"all"}


def feedback_dict(feedback: UserFeedback, project) -> dict:
    issue = feedback.issue
    data = feedback.data or {}
    return {
        "id": feedback.pk,
        "feedbackId": feedback.feedback_id,
        "eventId": feedback.event_id or None,
        "issue": {"id": issue.pk, "shortId": short_id(issue, project), "title": issue.title, "status": issue.status}
        if issue
        else None,
        "source": feedback.source,
        "status": feedback.status,
        "name": feedback.name,
        "email": feedback.email,
        "message": feedback.message,
        "url": feedback.url or None,
        "environment": feedback.environment or None,
        "release": feedback.release or None,
        "userAgent": feedback.user_agent or None,
        "replayId": feedback.replay_id or None,
        "user": data.get("user") or None,
        "tags": data.get("tags") or [],
        "sdk": data.get("sdk") or None,
        "createdAt": iso(feedback.created_at),
        "receivedAt": iso(feedback.received_at),
    }


class StatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=FeedbackStatus.values)


class BulkStatusSerializer(StatusSerializer):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000)


class FeedbackListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        params = request.query_params
        status = params.get("status") or FeedbackStatus.UNRESOLVED
        if status not in STATUS_FILTERS:
            raise bad_request("Estado inválido.")
        rows = UserFeedback.objects.filter(project=project_obj).select_related("issue")
        if status != "all":
            rows = rows.filter(status=status)
        query = (params.get("query") or "").strip()
        if query:
            rows = rows.filter(
                Q(message__icontains=query)
                | Q(email__icontains=query)
                | Q(name__icontains=query)
                | Q(url__icontains=query)
                | Q(event_id=query.replace("-", "").lower())
            )
        for param, field in (("environment", "environment"), ("release", "release")):
            value = (params.get(param) or "").strip()
            if value:
                rows = rows.filter(**{field: value})
        source = (params.get("source") or "").strip()
        if source:
            if source not in FeedbackSource.values:
                raise bad_request("Origen inválido.")
            rows = rows.filter(source=source)
        issue_id = (params.get("issue") or "").strip()
        if issue_id:
            if not issue_id.isdigit():
                raise bad_request("Parámetro `issue` inválido.")
            rows = rows.filter(issue_id=int(issue_id))
        linked = params.get("linked")
        if linked in ("true", "false"):
            rows = rows.filter(issue__isnull=linked == "false")

        total = rows.count()
        page, limit, offset, pages = paginate(request, total)
        results = [feedback_dict(f, project_obj) for f in rows.order_by("-created_at", "-id")[offset : offset + limit]]
        counts = dict(
            UserFeedback.objects.filter(project=project_obj)
            .values("status")
            .annotate(n=Count("id"))
            .order_by()
            .values_list("status", "n")
        )
        return Response(
            {
                "results": results,
                "total": total,
                "page": page,
                "pages": pages,
                "counts": {s: counts.get(s, 0) for s in FeedbackStatus.values},
            }
        )

    def patch(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        serializer = BulkStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        updated = UserFeedback.objects.filter(project=project_obj, pk__in=serializer.validated_data["ids"]).update(
            status=serializer.validated_data["status"]
        )
        return Response({"updated": updated})


def _get_feedback(project_obj, feedback_id) -> UserFeedback:
    feedback = UserFeedback.objects.select_related("issue").filter(project=project_obj, pk=feedback_id).first()
    if feedback is None:
        raise exceptions.NotFound("Feedback no encontrado.")
    return feedback


class FeedbackDetailView(APIView):
    def get(self, request, org, project, feedback_id):
        _, project_obj = get_project(request, org, project)
        return Response(feedback_dict(_get_feedback(project_obj, feedback_id), project_obj))

    def patch(self, request, org, project, feedback_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        feedback = _get_feedback(project_obj, feedback_id)
        serializer = StatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        feedback.status = serializer.validated_data["status"]
        feedback.save(update_fields=["status"])
        return Response(feedback_dict(feedback, project_obj))

    def delete(self, request, org, project, feedback_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        require_platform_admin(request, "eliminar feedback")
        feedback = _get_feedback(project_obj, feedback_id)
        audit.log(request, membership.organization, "feedback.delete", target=("feedback", feedback.pk, ""))
        feedback.delete()
        return no_content()


class FeedbackCountsView(APIView):
    """`GET .../feedback/counts?issues=1,2,3` -> `{"<issueId>": n}` (feedback per issue, any status)."""

    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        raw = [p for p in (request.query_params.get("issues") or "").split(",") if p.strip()]
        if len(raw) > 200 or not all(p.strip().isdigit() for p in raw):
            raise bad_request("Parámetro `issues` inválido.")
        ids = Issue.objects.filter(project=project_obj, pk__in=[int(p) for p in raw]).values_list("pk", flat=True)
        counts = dict(
            UserFeedback.objects.filter(issue_id__in=list(ids))
            .values("issue_id")
            .annotate(n=Count("id"))
            .order_by()
            .values_list("issue_id", "n")
        )
        return Response({str(k): v for k, v in counts.items()})
