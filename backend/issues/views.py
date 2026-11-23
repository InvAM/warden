import re
from collections import Counter, defaultdict

from django.db import transaction
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.fields.json import KeyTransform
from django.db.models.functions import Coalesce
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.platform import require_platform_admin
from orgs.models import Role
from orgs.services import assignable_user
from warden.api import bad_request, get_project, iso, no_content, paginate

from . import quality, workflow
from .models import Event, Issue, IssueStatus, base36
from .search import SearchError, issue_filter, parse_query, single_short_id
from .stats import daily_series, hourly_series

SORTS = {"lastSeen", "firstSeen", "count", "users"}
STATUS_FILTERS = set(IssueStatus.values) | {"all"}
TAG_SAMPLE_SIZE = 5000
TAG_KEYS = 15
TAG_TOP_VALUES = 5


# --- serialization ----------------------------------------------------------------------------


def short_id(issue: Issue, project) -> str:
    return f"{project.short_prefix}-{base36(issue.short_id)}"


def _metadata(issue: Issue) -> dict:
    meta = issue.metadata or {}
    return {key: meta.get(key) for key in ("type", "value", "filename", "function")}


def issue_summary(issue: Issue, project, count: int, user_count: int, series: list[int]) -> dict:
    return {
        "id": issue.pk,
        "shortId": short_id(issue, project),
        "title": issue.title,
        "culprit": issue.culprit,
        "level": issue.level,
        "platform": issue.platform,
        "status": issue.status,
        "firstSeen": iso(issue.first_seen),
        "lastSeen": iso(issue.last_seen),
        "count": count,
        "userCount": user_count,
        "metadata": _metadata(issue),
        "series24h": series,
    }


def _user_counts(events) -> dict[int, int]:
    return dict(
        events.exclude(user_key="")
        .values("issue_id")
        .annotate(n=Count("user_key", distinct=True))
        .order_by()
        .values_list("issue_id", "n")
    )


def issue_detail(issue: Issue, project) -> dict:
    events = Event.objects.filter(issue=issue)
    data = issue_summary(
        issue,
        project,
        count=issue.times_seen,
        user_count=_user_counts(events).get(issue.pk, 0),
        series=hourly_series(events, "issue_id").get(issue.pk, [0] * 24),
    )
    environments = (
        events.exclude(environment="").values("environment").annotate(n=Count("id")).order_by("-n", "environment")
    )
    latest = events.order_by("-timestamp", "-id").values_list("event_id", flat=True).first()
    oldest = events.order_by("timestamp", "id").values_list("event_id", flat=True).first()
    data.update(
        {
            "firstRelease": issue.first_release or None,
            "lastRelease": issue.last_release or None,
            "environments": [{"name": row["environment"], "count": row["n"]} for row in environments],
            "tags": _tag_distribution(events),
            "series14d": daily_series(events, 14),
            "latestEventId": latest,
            "oldestEventId": oldest,
        }
    )
    return data


def _tag_distribution(events) -> list[dict]:
    """Top values per tag key, computed over the most recent events of the issue."""
    values: dict[str, Counter] = defaultdict(Counter)
    for tags in events.order_by("-timestamp").values_list("tags", flat=True)[:TAG_SAMPLE_SIZE]:
        for pair in tags or []:
            if isinstance(pair, list) and len(pair) == 2:
                values[str(pair[0])][str(pair[1])] += 1
    totals = sorted(((sum(c.values()), key) for key, c in values.items()), key=lambda t: (-t[0], t[1]))
    return [
        {
            "key": key,
            "totalValues": total,
            "topValues": [{"value": v, "count": n} for v, n in values[key].most_common(TAG_TOP_VALUES)],
        }
        for total, key in totals[:TAG_KEYS]
    ]


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _camel_keys(obj: dict | None) -> dict | None:
    if not isinstance(obj, dict):
        return None
    return {_camel(k): v for k, v in obj.items()}


def frame_dict(frame: dict) -> dict:
    return {
        "filename": frame.get("filename"),
        "absPath": frame.get("abs_path"),
        "module": frame.get("module"),
        "function": frame.get("function"),
        "lineno": frame.get("lineno"),
        "colno": frame.get("colno"),
        "inApp": bool(frame.get("in_app")),
        "contextLine": frame.get("context_line"),
        "preContext": frame.get("pre_context") or [],
        "postContext": frame.get("post_context") or [],
        "vars": frame.get("vars"),
    }


def stacktrace_dict(stacktrace: dict | None) -> dict | None:
    if not stacktrace or not stacktrace.get("frames"):
        return None
    return {"frames": [frame_dict(f) for f in stacktrace["frames"]]}


def exception_dict(exception: dict | None) -> dict | None:
    if not exception or not exception.get("values"):
        return None
    return {
        "values": [
            {
                "type": value.get("type"),
                "value": value.get("value"),
                "module": value.get("module"),
                "mechanism": value.get("mechanism"),
                "stacktrace": stacktrace_dict(value.get("stacktrace")),
            }
            for value in exception["values"]
        ]
    }


def threads_dict(threads: dict | None) -> dict | None:
    if not threads or not threads.get("values"):
        return None
    return {
        "values": [
            {
                "id": thread.get("id"),
                "name": thread.get("name"),
                "crashed": thread.get("crashed", False),
                "current": thread.get("current", False),
                "main": thread.get("main", False),
                "stacktrace": stacktrace_dict(thread.get("stacktrace")),
            }
            for thread in threads["values"]
        ]
    }


def event_summary(row: dict) -> dict:
    return {
        "eventId": row["event_id"],
        "timestamp": iso(row["timestamp"]),
        "title": row["title"],
        "level": row["level"],
        "environment": row["environment"] or None,
        "release": row["release"] or None,
        "user": _camel_keys(row.get("user")),
    }


def event_detail(event: Event, previous_id: str | None, next_id: str | None) -> dict:
    data = event.data or {}
    return {
        "eventId": event.event_id,
        "issueId": event.issue_id,
        "timestamp": iso(event.timestamp),
        "receivedAt": iso(event.received_at),
        "level": event.level,
        "platform": event.platform,
        "environment": event.environment or None,
        "release": event.release or None,
        "title": event.title,
        "message": event.message or None,
        "culprit": data.get("culprit") or None,
        "tags": event.tags or [],
        "user": _camel_keys(data.get("user")),
        "request": _camel_keys(data.get("request")),
        "contexts": data.get("contexts") or {},
        "sdk": data.get("sdk"),
        "extra": data.get("extra") or {},
        "fingerprint": data.get("fingerprint") or ["{{ default }}"],
        "transaction": data.get("transaction"),
        "serverName": data.get("server_name"),
        "exception": exception_dict(data.get("exception")),
        "threads": threads_dict(data.get("threads")),
        "breadcrumbs": data.get("breadcrumbs") or [],
        # "Mejoras sugeridas": code-quality rules over the stack trace (issues/quality.py).
        "suggestions": quality.suggestions(data, event.platform, event.release),
        "previousEventId": previous_id,
        "nextEventId": next_id,
    }


# --- views ------------------------------------------------------------------------------------


class AssigneeField(serializers.Field):
    """`assignedTo`: a user id, an email or null (unassign)."""

    def to_internal_value(self, data):
        if data is None or data == "":
            return None
        if isinstance(data, bool) or not isinstance(data, int | str):
            raise serializers.ValidationError("Usuario inválido.")
        return data

    def to_representation(self, value):  # pragma: no cover - write-only
        return value


class IssueUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=IssueStatus.values, required=False)
    assignedTo = AssigneeField(required=False, allow_null=True)  # camelCase API fields
    isBookmarked = serializers.BooleanField(required=False)
    isSubscribed = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Indica qué cambiar: status, assignedTo, isBookmarked o isSubscribed.")
        return attrs


class BulkUpdateSerializer(IssueUpdateSerializer):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000)


def _resolve_assignee(value, project):
    """Map `assignedTo` to an org member or a Pattern admin (None = unassign). Anyone else is rejected."""
    if value is None:
        return None
    user = assignable_user(project.organization, value)
    if user is None:
        raise bad_request("El usuario no es miembro de la organización.")
    return user


def apply_update(issues, data: dict, project, user) -> None:
    """Apply an `IssueUpdateSerializer` payload to a queryset of issues (status, assignee, bookmark, subscription)."""
    assignee = _resolve_assignee(data["assignedTo"], project) if "assignedTo" in data else None
    with transaction.atomic():
        if "assignedTo" in data:
            for issue in issues.select_related("project", "assigned_to"):
                workflow.assign(issue, assignee, user)
        if "status" in data:
            workflow.set_status(issues, data["status"], user)
        if "isBookmarked" in data:
            workflow.set_bookmarked(list(issues), user, data["isBookmarked"])
        if "isSubscribed" in data:
            workflow.set_subscribed(list(issues), user, data["isSubscribed"])


def _with_workflow(data: dict, issue: Issue, user) -> dict:
    data.update(workflow.workflow_fields([issue], user).get(issue.pk, {}))
    return data


def _parse_short_id(query: str, project) -> int | None:
    match = re.fullmatch(r"(.+)-([0-9A-Za-z]{1,8})", query.strip())
    if not match or match.group(1).upper() != project.short_prefix:
        return None
    return int(match.group(2), 36)


class IssueListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        params = request.query_params
        status = params.get("status") or IssueStatus.UNRESOLVED
        sort = params.get("sort") or "lastSeen"
        if status not in STATUS_FILTERS:
            raise bad_request("Estado inválido.")
        if sort not in SORTS:
            raise bad_request("Orden inválido.")
        query = (params.get("query") or "").strip()
        environment = (params.get("environment") or "").strip()
        release = (params.get("release") or "").strip()
        level = (params.get("level") or "").strip()

        try:
            parsed = parse_query(query)
        except SearchError as exc:
            raise bad_request(str(exc)) from None

        def short_id_of(text):
            return _parse_short_id(text, project_obj)

        issues = Issue.objects.filter(project=project_obj)
        # Event scope used for counts / users / series (narrowed by environment).
        events = Event.objects.filter(project=project_obj)
        if environment:
            events = events.filter(environment=environment)

        short = single_short_id(parsed, short_id_of)
        if short is not None:
            # Exact short id lookup jumps straight to that issue, whatever the other filters say.
            issues = issues.filter(short_id=short)
        else:
            # `is:resolved` (etc.) in the query wins over the `status` param.
            if status != "all" and not parsed.has_status:
                issues = issues.filter(status=status)
            if level:
                issues = issues.filter(level=level)
            event_q = Q()
            if environment:
                event_q &= Q(environment=environment)
            if release:
                event_q &= Q(release=release)
            issues = issues.filter(
                issue_filter(parsed, project=project_obj, user=request.user, short_id_of=short_id_of, event_q=event_q)
            )

        if sort == "count" and environment:
            env_count = (
                Event.objects.filter(issue=OuterRef("pk"), environment=environment)
                .order_by()
                .values("issue")
                .annotate(n=Count("id"))
                .values("n")[:1]
            )
            issues = issues.annotate(sort_count=Coalesce(Subquery(env_count, output_field=IntegerField()), Value(0)))
            order = ["-sort_count", "-last_seen"]
        elif sort == "users":
            user_events = Event.objects.filter(issue=OuterRef("pk")).exclude(user_key="")
            if environment:
                user_events = user_events.filter(environment=environment)
            user_count = (
                user_events.order_by().values("issue").annotate(n=Count("user_key", distinct=True)).values("n")[:1]
            )
            issues = issues.annotate(sort_users=Coalesce(Subquery(user_count, output_field=IntegerField()), Value(0)))
            order = ["-sort_users", "-last_seen"]
        else:
            order = {"lastSeen": ["-last_seen"], "firstSeen": ["-first_seen"], "count": ["-times_seen", "-last_seen"]}[
                sort
            ]

        total = issues.count()
        page, limit, offset, pages = paginate(request, total)
        page_issues = list(issues.select_related("assigned_to").order_by(*order, "-id")[offset : offset + limit])
        ids = [i.pk for i in page_issues]
        page_events = events.filter(issue_id__in=ids)
        series = hourly_series(page_events, "issue_id")
        users = _user_counts(page_events)
        counts = (
            dict(page_events.values("issue_id").annotate(n=Count("id")).order_by().values_list("issue_id", "n"))
            if environment
            else {}
        )
        extra = workflow.workflow_fields(page_issues, request.user)
        results = [
            {
                **issue_summary(
                    issue,
                    project_obj,
                    count=counts.get(issue.pk, 0) if environment else issue.times_seen,
                    user_count=users.get(issue.pk, 0),
                    series=series.get(issue.pk, [0] * 24),
                ),
                **extra.get(issue.pk, {}),
            }
            for issue in page_issues
        ]
        return Response({"results": results, "total": total, "page": page, "pages": pages})

    def patch(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        serializer = BulkUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        issues = Issue.objects.filter(project=project_obj, pk__in=data.pop("ids"))
        updated = issues.count()
        apply_update(issues, data, project_obj, request.user)
        return Response({"updated": updated})


def _get_issue(project_obj, issue_id) -> Issue:
    issue = Issue.objects.filter(project=project_obj, pk=issue_id).first()
    if issue is None:
        raise exceptions.NotFound("Issue no encontrado.")
    return issue


class IssueDetailView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _get_issue(project_obj, issue_id)
        return Response(_with_workflow(issue_detail(issue, project_obj), issue, request.user))

    def patch(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _get_issue(project_obj, issue_id)
        serializer = IssueUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        apply_update(Issue.objects.filter(pk=issue.pk), serializer.validated_data, project_obj, request.user)
        issue.refresh_from_db()
        return Response(_with_workflow(issue_detail(issue, project_obj), issue, request.user))

    def delete(self, request, org, project, issue_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        require_platform_admin(request, "eliminar issues y sus eventos")
        issue = _get_issue(project_obj, issue_id)
        data = {"project": project_obj.slug, "shortId": issue.short_id_display}
        audit.log(request, membership.organization, "issue.delete", target=("issue", issue.pk, issue.title), data=data)
        issue.delete()
        return no_content()


class IssueEventsView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _get_issue(project_obj, issue_id)
        events = Event.objects.filter(issue=issue)
        total = events.count()
        page, limit, offset, pages = paginate(request, total)
        rows = events.order_by("-timestamp", "-id").values(
            "event_id", "timestamp", "title", "level", "environment", "release", user=KeyTransform("user", "data")
        )[offset : offset + limit]
        return Response({"results": [event_summary(r) for r in rows], "total": total, "page": page, "pages": pages})


class EventDetailView(APIView):
    def get(self, request, org, project, issue_id, event_id):
        _, project_obj = get_project(request, org, project)
        issue = _get_issue(project_obj, issue_id)
        events = Event.objects.filter(issue=issue)
        if event_id == "latest":
            event = events.order_by("-timestamp", "-id").first()
        elif event_id == "oldest":
            event = events.order_by("timestamp", "id").first()
        else:
            event = events.filter(event_id=event_id.replace("-", "").lower()).first()
        if event is None:
            raise exceptions.NotFound("Evento no encontrado.")
        older = (
            events.filter(Q(timestamp__lt=event.timestamp) | Q(timestamp=event.timestamp, id__lt=event.pk))
            .order_by("-timestamp", "-id")
            .values_list("event_id", flat=True)
            .first()
        )
        newer = (
            events.filter(Q(timestamp__gt=event.timestamp) | Q(timestamp=event.timestamp, id__gt=event.pk))
            .order_by("timestamp", "id")
            .values_list("event_id", flat=True)
            .first()
        )
        return Response(event_detail(event, older, newer))
