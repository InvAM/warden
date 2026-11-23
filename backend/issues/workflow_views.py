"""Issue workflow endpoints: activity / comments, merge / unmerge, saved / pinned / recent searches, search keys.

Status, assignment, bookmarks and subscriptions are changed through `PATCH .../issues[/{id}]` (see `views.py`).
"""

from collections import Counter, defaultdict

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orgs.models import Role, role_at_least
from warden.api import bad_request, get_project, iso, no_content, paginate

from . import workflow
from .merge import MergeError, issue_hashes, merge_issues, unmerge
from .models import (
    Activity,
    ActivityKind,
    Event,
    PinnedSearch,
    RecentSearch,
    SavedSearch,
    SearchVisibility,
)
from .search import SearchError, parse_query
from .views import SORTS, _get_issue

MAX_RECENT = 10
KEEP_RECENT = 30
TAG_SAMPLE = 2000
TAG_TOP = 10
ORG_SEARCH_DENIED = "Solo los administradores pueden guardar búsquedas para toda la organización."


# --- activity / comments ----------------------------------------------------------------------


class IssueActivityView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _get_issue(project_obj, issue_id)
        activities = Activity.objects.filter(issue=issue)
        total = activities.count()
        page, limit, offset, pages = paginate(request, total, default_limit=100, max_limit=200)
        rows = activities.select_related("user").order_by("-created_at", "-id")[offset : offset + limit]
        return Response(
            {"results": [workflow.activity_dict(a) for a in rows], "total": total, "page": page, "pages": pages}
        )


class CommentSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=workflow.MAX_COMMENT_LENGTH, allow_blank=True, trim_whitespace=True)

    def validate_text(self, value):
        value = workflow.clean_comment(value)
        if not value:
            raise serializers.ValidationError("El comentario no puede estar vacío.")
        return value


def _comment_text(request) -> str:
    serializer = CommentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data["text"]


class CommentListView(APIView):
    def post(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _get_issue(project_obj, issue_id)
        text = _comment_text(request)
        with transaction.atomic():
            activity = workflow.add_comment(issue, request.user, text)
        return Response(workflow.activity_dict(activity), status=status.HTTP_201_CREATED)


class CommentDetailView(APIView):
    def _comment(self, request, org, project, issue_id, comment_id):
        membership, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _get_issue(project_obj, issue_id)
        comment = (
            Activity.objects.select_related("user").filter(issue=issue, pk=comment_id, kind=ActivityKind.NOTE).first()
        )
        if comment is None:
            raise exceptions.NotFound("Comentario no encontrado.")
        return membership, comment

    def patch(self, request, org, project, issue_id, comment_id):
        _, comment = self._comment(request, org, project, issue_id, comment_id)
        if comment.user_id != request.user.pk:
            raise exceptions.PermissionDenied("Solo puedes editar tus propios comentarios.")
        comment.data = {**(comment.data or {}), "text": _comment_text(request)}
        comment.edited_at = timezone.now()
        comment.save(update_fields=["data", "edited_at"])
        return Response(workflow.activity_dict(comment))

    def delete(self, request, org, project, issue_id, comment_id):
        membership, comment = self._comment(request, org, project, issue_id, comment_id)
        if comment.user_id != request.user.pk and not role_at_least(membership.role, Role.ADMIN):
            raise exceptions.PermissionDenied("Solo puedes eliminar tus propios comentarios.")
        comment.delete()
        return no_content()


# --- merge / unmerge --------------------------------------------------------------------------


class MergeSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=2, max_length=100)
    primaryId = serializers.IntegerField(min_value=1, required=False, allow_null=True)  # camelCase API field


class IssueMergeView(APIView):
    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        serializer = MergeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            primary, merged = merge_issues(project_obj, data["ids"], request.user, data.get("primaryId"))
        except MergeError as exc:
            raise bad_request(str(exc)) from None
        return Response({"primaryId": primary.pk, "shortId": primary.short_id_display, "merged": len(merged)})


class IssueHashesView(APIView):
    def get(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project)
        issue = _get_issue(project_obj, issue_id)
        rows = issue_hashes(issue)
        for row in rows:
            row["lastSeen"] = iso(row["lastSeen"])
        return Response({"results": rows})


class UnmergeSerializer(serializers.Serializer):
    hashes = serializers.ListField(
        child=serializers.RegexField(r"^[0-9a-fA-F]{1,40}$", max_length=40), min_length=1, max_length=100
    )


class IssueUnmergeView(APIView):
    def post(self, request, org, project, issue_id):
        _, project_obj = get_project(request, org, project, Role.MEMBER)
        issue = _get_issue(project_obj, issue_id)
        serializer = UnmergeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            new_issue, moved = unmerge(issue, serializer.validated_data["hashes"], request.user)
        except MergeError as exc:
            raise bad_request(str(exc)) from None
        return Response(
            {
                "newIssueId": new_issue.pk if new_issue else None,
                "shortId": new_issue.short_id_display if new_issue else None,
                "moved": moved,
            }
        )


# --- saved / pinned / recent searches ---------------------------------------------------------


def _validate_query(value: str) -> str:
    value = (value or "").strip()
    try:
        parse_query(value)
    except SearchError as exc:
        raise serializers.ValidationError(str(exc)) from None
    return value


class SavedSearchSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    query = serializers.CharField(max_length=1000, allow_blank=True)
    sort = serializers.ChoiceField(choices=sorted(SORTS), required=False, default="lastSeen")
    visibility = serializers.ChoiceField(choices=SearchVisibility.values, required=False, default="owner")
    allProjects = serializers.BooleanField(required=False, default=False)  # camelCase API field

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("El nombre no puede estar vacío.")
        return value

    def validate_query(self, value):
        return _validate_query(value)


def saved_search_dict(search: SavedSearch, user, membership) -> dict:
    return {
        "id": search.pk,
        "name": search.name,
        "query": search.query,
        "sort": search.sort,
        "visibility": search.visibility,
        "allProjects": search.project_id is None,
        "owner": workflow.user_dict(search.owner),
        "isOwn": search.owner_id == user.pk,
        "canEdit": _can_edit_search(search, user, membership),
        "createdAt": iso(search.created_at),
    }


def _can_edit_search(search: SavedSearch, user, membership) -> bool:
    if search.visibility == SearchVisibility.ORGANIZATION:
        return role_at_least(membership.role, Role.ADMIN)
    return search.owner_id == user.pk


def _visible_searches(project, user):
    return SavedSearch.objects.filter(
        Q(project=project) | Q(project__isnull=True),
        organization_id=project.organization_id,
    ).filter(Q(visibility=SearchVisibility.ORGANIZATION) | Q(owner=user))


class SavedSearchListView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        searches = _visible_searches(project_obj, request.user).select_related("owner")
        return Response([saved_search_dict(s, request.user, membership) for s in searches])

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        serializer = SavedSearchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["visibility"] == SearchVisibility.ORGANIZATION and not role_at_least(membership.role, Role.ADMIN):
            raise exceptions.PermissionDenied(ORG_SEARCH_DENIED)
        search = SavedSearch.objects.create(
            organization_id=project_obj.organization_id,
            project=None if data["allProjects"] else project_obj,
            owner=request.user,
            visibility=data["visibility"],
            name=data["name"],
            query=data["query"],
            sort=data["sort"],
        )
        return Response(saved_search_dict(search, request.user, membership), status=status.HTTP_201_CREATED)


class SavedSearchDetailView(APIView):
    def _search(self, request, org, project, search_id):
        membership, project_obj = get_project(request, org, project)
        search = _visible_searches(project_obj, request.user).select_related("owner").filter(pk=search_id).first()
        if search is None:
            raise exceptions.NotFound("Búsqueda no encontrada.")
        if not _can_edit_search(search, request.user, membership):
            raise exceptions.PermissionDenied("No puedes modificar esta búsqueda guardada.")
        return membership, project_obj, search

    def patch(self, request, org, project, search_id):
        membership, project_obj, search = self._search(request, org, project, search_id)
        serializer = SavedSearchSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if (
            data.get("visibility") == SearchVisibility.ORGANIZATION
            and search.visibility != SearchVisibility.ORGANIZATION
            and not role_at_least(membership.role, Role.ADMIN)
        ):
            raise exceptions.PermissionDenied(ORG_SEARCH_DENIED)
        for field in ("name", "query", "sort", "visibility"):
            if field in data:
                setattr(search, field, data[field])
        if "allProjects" in data:
            search.project = None if data["allProjects"] else project_obj
        search.save()
        return Response(saved_search_dict(search, request.user, membership))

    def delete(self, request, org, project, search_id):
        _, _, search = self._search(request, org, project, search_id)
        search.delete()
        return no_content()


class PinnedSearchSerializer(serializers.Serializer):
    query = serializers.CharField(max_length=1000, allow_blank=True)
    sort = serializers.ChoiceField(choices=sorted(SORTS), required=False, default="lastSeen")

    def validate_query(self, value):
        return _validate_query(value)


def _pinned_dict(pinned: PinnedSearch | None) -> dict:
    return {"pinned": {"query": pinned.query, "sort": pinned.sort} if pinned else None}


class PinnedSearchView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        return Response(_pinned_dict(PinnedSearch.objects.filter(user=request.user, project=project_obj).first()))

    def put(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        serializer = PinnedSearchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pinned, _ = PinnedSearch.objects.update_or_create(
            user=request.user, project=project_obj, defaults=dict(serializer.validated_data)
        )
        return Response(_pinned_dict(pinned))

    def delete(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        PinnedSearch.objects.filter(user=request.user, project=project_obj).delete()
        return no_content()


class RecentSearchView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        rows = RecentSearch.objects.filter(user=request.user, project=project_obj).order_by("-last_used", "-id")
        return Response([{"query": r.query, "lastUsed": iso(r.last_used)} for r in rows[:MAX_RECENT]])

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        query = request.data.get("query") if isinstance(request.data, dict) else None
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise bad_request("Búsqueda inválida.")
        query = query.strip()
        RecentSearch.objects.update_or_create(
            user=request.user, project=project_obj, query=query, defaults={"last_used": timezone.now()}
        )
        stale = RecentSearch.objects.filter(user=request.user, project=project_obj).order_by("-last_used", "-id")[
            KEEP_RECENT:
        ]
        RecentSearch.objects.filter(pk__in=list(stale.values_list("pk", flat=True))).delete()
        return Response(status=status.HTTP_201_CREATED, data={"query": query})

    def delete(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        RecentSearch.objects.filter(user=request.user, project=project_obj).delete()
        return no_content()


# --- autocomplete -----------------------------------------------------------------------------


class SearchTagsView(APIView):
    """Tag keys and their most common values, from the project's most recent events (search autocomplete)."""

    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        values: dict[str, Counter] = defaultdict(Counter)
        rows = (
            Event.objects.filter(project=project_obj).order_by("-timestamp").values_list("tags", flat=True)[:TAG_SAMPLE]
        )
        for tags in rows:
            for pair in tags or []:
                if isinstance(pair, list) and len(pair) == 2:
                    values[str(pair[0])][str(pair[1])] += 1
        keys = sorted(values, key=lambda k: (-sum(values[k].values()), k))
        return Response(
            [
                {
                    "key": key,
                    "count": sum(values[key].values()),
                    "values": [v for v, _ in values[key].most_common(TAG_TOP)],
                }
                for key in keys
            ]
        )
