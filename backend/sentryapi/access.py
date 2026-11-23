"""Authorization for the Sentry-compatible API: bearer token scopes + organization membership."""

from rest_framework import exceptions
from rest_framework.permissions import BasePermission

from access.platform import ADMIN as PLATFORM_ADMIN
from access.platform import SUPERVISOR as PLATFORM_SUPERVISOR
from access.platform import data_platform_role
from apitokens.authentication import TokenAuth
from apitokens.tokens import has_scope
from orgs.models import Membership, Organization, Project, Role
from warden.api import (
    active_memberships,
    http_request,
    is_write,
    meets_role,
    sees_all_projects,
    visible_projects,
)


class HasToken(BasePermission):
    message = "Se requiere un token de API (Authorization: Bearer <token>)."

    def has_permission(self, request, view):
        return isinstance(request.auth, TokenAuth)


def _check_scope(request, scope: str) -> None:
    if not has_scope(request.auth.scopes, scope):
        raise exceptions.PermissionDenied(f"El token no tiene el scope `{scope}`.")


def get_org(request, org_slug: str, scope: str, min_role: str = Role.MEMBER) -> Organization:
    """The organization if the token may access it with `scope` (non-members get 404, like the web API).

    The projects the token may use are attached to it (see `token_projects`): every project for organization
    tokens, the member's visible projects (teams / open membership) for personal tokens.

    Personal tokens of Pattern (platform roles, see `access.platform`) reach every organization: a Pattern admin's
    acts as an owner, a Pattern supervisor's only reads (403 on any write, whatever its scopes). The role is read on
    every request, so revoking it cuts the token's access at once. Scopes still apply.
    """
    auth: TokenAuth = request.auth
    if auth.kind == "org":
        if auth.organization_slug != org_slug:
            raise exceptions.NotFound("Organización no encontrada.")
        organization = Organization.objects.filter(pk=auth.organization_id).first()
        if organization is None:
            raise exceptions.NotFound("Organización no encontrada.")
        organization._token_projects = Project.objects.filter(organization=organization)
        organization._token_restricted = False
    else:
        membership = (
            active_memberships(Membership.objects.select_related("organization"))
            .filter(organization__slug=org_slug, user=request.user)
            .first()
        )
        platform = data_platform_role(request.user)
        if membership is None:
            if platform is None:
                raise exceptions.NotFound("Organización no encontrada.")
            organization = Organization.objects.filter(slug=org_slug).first()
            if organization is None:
                raise exceptions.NotFound("Organización no encontrada.")
            role = Role.OWNER if platform == PLATFORM_ADMIN else Role.VIEWER
            membership = Membership(organization=organization, user=request.user, role=role)
            membership.platform = platform
            if platform == PLATFORM_SUPERVISOR:
                _audit_supervisor_token(request, organization)
        elif platform == PLATFORM_ADMIN:
            membership.role = Role.OWNER  # in memory only, like the web API
            membership.platform = platform
        # Read by `access.middleware.PlatformAuditMiddleware` (writes by Pattern are always audited).
        http_request(request)._warden_organization = membership.organization
        if membership.role == Role.VIEWER and is_write(request):
            # A viewer's personal tokens only read, whatever scopes they were created with.
            raise exceptions.PermissionDenied("Tu rol es de solo lectura: el token solo puede leer.")
        if not meets_role(request, membership.role, min_role, getattr(membership, "platform", None)):
            raise exceptions.PermissionDenied("Tu rol no permite esta acción.")
        organization = membership.organization
        organization._token_projects = visible_projects(membership)
        organization._token_restricted = not sees_all_projects(membership)
    _check_scope(request, scope)
    return organization


def get_project(request, org_slug: str, project_slug: str, scope: str, min_role: str = Role.MEMBER) -> Project:
    organization = get_org(request, org_slug, scope, min_role)
    project = find_project(organization, project_slug)
    if project is None:
        raise exceptions.NotFound("Proyecto no encontrado.")
    project.organization = organization  # keeps the token's project visibility for later lookups
    return project


def token_projects(organization: Organization):
    """Projects of an organization returned by `get_org` that the token may access."""
    projects = getattr(organization, "_token_projects", None)
    return Project.objects.none() if projects is None else projects


def find_project(organization: Organization, ident) -> Project | None:
    qs = token_projects(organization)
    if isinstance(ident, int) or (isinstance(ident, str) and ident.isdigit()):
        found = qs.filter(pk=int(ident)).first()
        if found is not None:
            return found
    return qs.filter(slug=str(ident)).first()


def _audit_supervisor_token(request, organization) -> None:
    """A Pattern supervisor's token reading an organization: audited once per token, organization and day."""
    from django.utils import timezone

    from access import audit
    from access.models import AuditLogEntry

    token_id = request.auth.token_id
    today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    seen = AuditLogEntry.objects.filter(
        organization=organization,
        action="platform.supervisor_access",
        created_at__gte=today,
        data__tokenId=token_id,
    )
    if not seen.exists():
        audit.log(
            request,
            organization,
            "platform.supervisor_access",
            target=organization,
            data={"via": "token", "tokenId": token_id},
        )


def accessible_orgs(request):
    auth: TokenAuth = request.auth
    if auth.kind == "org":
        return Organization.objects.filter(pk=auth.organization_id)
    if data_platform_role(request.user) is not None:
        return Organization.objects.order_by("name")
    memberships = active_memberships(Membership.objects.filter(user=request.user))
    return Organization.objects.filter(pk__in=memberships.values("organization_id")).order_by("name")
