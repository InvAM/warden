"""`/scim/v2/{org}/` routes (included from `warden/urls.py`)."""

from django.urls import re_path

from . import scim

ORG = r"(?P<org>[-a-zA-Z0-9_]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{ORG}/{pattern}/?$", view, name=name)


urlpatterns = [
    route(r"ServiceProviderConfig", scim.ServiceProviderConfigView.as_view(), "scim-spc"),
    route(r"Schemas", scim.SchemasView.as_view(), "scim-schemas"),
    route(r"Schemas/(?P<schema_id>[^/]+)", scim.SchemasView.as_view(), "scim-schema"),
    route(r"ResourceTypes", scim.ResourceTypesView.as_view(), "scim-resource-types"),
    route(r"ResourceTypes/(?P<type_id>[^/]+)", scim.ResourceTypesView.as_view(), "scim-resource-type"),
    route(r"Users", scim.UsersView.as_view(), "scim-users"),
    route(r"Users/(?P<user_id>[^/]+)", scim.UserDetailView.as_view(), "scim-user"),
    route(r"Groups", scim.GroupsView.as_view(), "scim-groups"),
    route(r"Groups/(?P<group_id>[^/]+)", scim.GroupDetailView.as_view(), "scim-group"),
]


def scim_not_found(request, *args, **kwargs):
    return scim.error_response(scim.ScimError(404, "Recurso SCIM no encontrado."))


urlpatterns.append(re_path(r"", scim_not_found))
