"""Issue workflow routes, included from `warden/api_urls.py`."""

from django.urls import re_path

from . import workflow_views as views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"
ISSUE = rf"{PROJECT}/issues/(?P<issue_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{PROJECT}/issues/merge", views.IssueMergeView.as_view(), "issue-merge"),
    route(rf"{ISSUE}/activity", views.IssueActivityView.as_view(), "issue-activity"),
    route(rf"{ISSUE}/comments", views.CommentListView.as_view(), "issue-comments"),
    route(rf"{ISSUE}/comments/(?P<comment_id>[0-9]+)", views.CommentDetailView.as_view(), "issue-comment-detail"),
    route(rf"{ISSUE}/hashes", views.IssueHashesView.as_view(), "issue-hashes"),
    route(rf"{ISSUE}/unmerge", views.IssueUnmergeView.as_view(), "issue-unmerge"),
    route(rf"{PROJECT}/saved-searches", views.SavedSearchListView.as_view(), "saved-searches"),
    route(rf"{PROJECT}/saved-searches/(?P<search_id>[0-9]+)", views.SavedSearchDetailView.as_view(), "saved-search"),
    route(rf"{PROJECT}/pinned-search", views.PinnedSearchView.as_view(), "pinned-search"),
    route(rf"{PROJECT}/recent-searches", views.RecentSearchView.as_view(), "recent-searches"),
    route(rf"{PROJECT}/search-tags", views.SearchTagsView.as_view(), "search-tags"),
]
