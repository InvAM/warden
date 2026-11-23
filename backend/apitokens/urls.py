"""Token management routes (session auth), included from `warden/api_urls.py`."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(r"me/api-tokens", views.UserTokenListView.as_view(), "user-api-tokens"),
    route(r"me/api-tokens/(?P<token_id>[0-9]+)", views.UserTokenDetailView.as_view(), "user-api-token-detail"),
    route(rf"orgs/(?P<org>{SLUG})/auth-tokens", views.OrgTokenListView.as_view(), "org-auth-tokens"),
    route(
        rf"orgs/(?P<org>{SLUG})/auth-tokens/(?P<token_id>[0-9]+)",
        views.OrgTokenDetailView.as_view(),
        "org-auth-token-detail",
    ),
]
