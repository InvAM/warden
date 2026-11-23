"""Shared web-API plumbing: error format, access control and helpers."""

import math
from datetime import UTC, datetime

from django.core.exceptions import ObjectDoesNotExist
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.http import Http404
from django.utils import timezone
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from access.platform import ADMIN as PLATFORM_ADMIN
from access.platform import SUPERVISOR as PLATFORM_SUPERVISOR
from access.platform import data_platform_role
from orgs.models import Membership, Organization, Project, Role, TeamMembership, role_at_least


def _first_error(detail) -> str:
    if isinstance(detail, dict):
        for value in detail.values():
            return _first_error(value)
    if isinstance(detail, list) and detail:
        return _first_error(detail[0])
    return str(detail)


def exception_handler(exc, context):
    """Every error is `{"detail": "<message in Spanish>"}` (validation errors also carry `errors`)."""
    if isinstance(exc, Http404):
        exc = exceptions.NotFound("No encontrado.")
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied("No tienes permiso para realizar esta acción.")
    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, exceptions.ValidationError):
        response.data = {"detail": _first_error(exc.detail), "errors": exc.detail}
    elif isinstance(response.data, dict) and "detail" in response.data:
        response.data = {"detail": str(response.data["detail"])}
    else:
        response.data = {"detail": _first_error(response.data)}
    extra = getattr(exc, "extra", None)
    if isinstance(extra, dict):
        response.data.update(extra)
    return response


class Conflict(exceptions.APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "Conflicto."


def bad_request(message: str):
    return exceptions.ValidationError({"detail": [message]})


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def no_content() -> Response:
    return Response(status=status.HTTP_204_NO_CONTENT)


# --- access control ---------------------------------------------------------------------------
#
# Every org/project endpoint goes through `get_membership` / `get_project`, which enforce:
# - membership (non-members get 404) and the minimum org role (403); expired memberships count as none;
# - platform roles (Pattern): a Pattern admin acts as an owner and a Pattern supervisor as a viewer in every
#   organization, through an unsaved `Membership` (`membership.platform` says which); see `access.platform`;
# - read-only roles: a `viewer` (and a Pattern supervisor) gets 403 on every unsafe method, except the URL names
#   in `READ_ONLY_WRITES` (their own session/preferences and previews that change nothing);
# - SSO-only sessions: a session opened through an organization's SAML IdP (and not through Google)
#   only reaches the organizations it was opened for; any other organization answers 404;
# - "require SSO": non-owner members of an organization that requires SSO must have signed in through
#   its IdP in this session (403 with `code: "sso_required"` and `ssoUrl`);
# - project visibility: with `open_membership` off, `member`s only see the projects of their teams
#   (admins and owners see every project); projects the caller cannot see answer 404.

# Session keys written by the SAML login (access app).
SSO_ORGS_SESSION_KEY = "warden_sso_orgs"  # ids of the organizations authenticated through SAML
SSO_ONLY_SESSION_KEY = "warden_sso_only"  # True when the session was opened by SAML (not Google/dev login)
# Organizations a Pattern supervisor already opened in this session (their access is audited once).
SUPERVISED_ORGS_SESSION_KEY = "warden_supervised_orgs"

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

# URL name -> unsafe methods a read-only role may call: nothing they change is shared with others.
READ_ONLY_WRITES = {
    "org-member-detail": {"DELETE"},  # leaving the organization (removing others still needs admin)
    "pinned-search": {"PUT", "DELETE"},  # their own pinned search
    "recent-searches": {"POST", "DELETE"},  # their own recent searches
    "privacy-test": {"POST"},  # scrubs a sample text with the saved rules (unsaved rules still need admin)
    "monitor-schedule-preview": {"POST"},  # next run times of a cron expression
    "code-mapping-resolve": {"POST"},  # links of stack frames to the repository (reads only)
    # Their own saved searches (sharing one with the organization still needs admin, see issues.workflow_views).
    "saved-searches": {"POST"},
    "saved-search": {"PATCH", "DELETE"},
}

READ_ONLY_DETAIL = "Tu rol es de solo lectura."


class SsoRequired(exceptions.PermissionDenied):
    default_code = "sso_required"

    def __init__(self, org_slug: str):
        super().__init__("Esta organización requiere iniciar sesión con SSO.")
        self.extra = {"code": "sso_required", "ssoUrl": f"/api/auth/saml/{org_slug}/login"}


def session_sso_orgs(request) -> set[int]:
    session = getattr(request, "session", None)
    if session is None:
        return set()
    return {int(v) for v in session.get(SSO_ORGS_SESSION_KEY, []) if str(v).isdigit()}


def session_is_sso_only(request) -> bool:
    session = getattr(request, "session", None)
    return bool(session is not None and session.get(SSO_ONLY_SESSION_KEY))


def org_requires_sso(organization) -> bool:
    try:
        config = organization.saml_config
    except (ObjectDoesNotExist, AttributeError):
        return False
    return bool(config.enabled and config.require_sso)


def active_memberships(queryset: QuerySet) -> QuerySet:
    """Memberships that still grant access (no `expires_at`, or in the future)."""
    return queryset.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))


def user_memberships(request) -> QuerySet:
    """The caller's memberships that this session may use (SSO-only sessions are scoped)."""
    memberships = active_memberships(Membership.objects.filter(user=request.user)).select_related("organization")
    if session_is_sso_only(request):
        memberships = memberships.filter(organization_id__in=session_sso_orgs(request))
    return memberships


def request_platform_role(request) -> str | None:
    """The caller's platform role that reaches organization data (admin / supervisor), unless the session was
    opened through a client's SSO. A platform manager is data-blind: None here, so only real memberships count."""
    if session_is_sso_only(request):
        return None
    return data_platform_role(getattr(request, "user", None))


def user_organizations(request) -> list[tuple[Organization, str, str | None]]:
    """(organization, role, platform role) of every organization the caller can open, by name.

    Pattern admins see every organization as owners; Pattern supervisors as viewers, unless their own
    membership gives them more."""
    platform = request_platform_role(request)
    rows = {m.organization_id: (m.organization, m.role, platform) for m in user_memberships(request)}
    if platform is not None:
        as_role = Role.OWNER if platform == PLATFORM_ADMIN else Role.VIEWER
        for organization in Organization.objects.exclude(pk__in=list(rows)):
            rows[organization.pk] = (organization, as_role, platform)
        if platform == PLATFORM_ADMIN:
            rows = {pk: (org, Role.OWNER, platform) for pk, (org, _role, _p) in rows.items()}
    return sorted(rows.values(), key=lambda row: row[0].name.lower())


def is_write(request) -> bool:
    """True for an unsafe method that is not one of the `READ_ONLY_WRITES`."""
    if request.method in SAFE_METHODS:
        return False
    match = getattr(request, "resolver_match", None)
    allowed = READ_ONLY_WRITES.get(match.url_name, set()) if match is not None else set()
    return request.method not in allowed


def meets_role(request, role: str, minimum: str, platform: str | None = None) -> bool:
    """`role` is enough for `minimum` in this request: viewers count as members to read, never to write; a
    Pattern supervisor reads everything (also the pages of admins), never writes."""
    if platform == PLATFORM_SUPERVISOR and request.method in SAFE_METHODS:
        return True
    if role == Role.VIEWER and minimum == Role.MEMBER:
        return not is_write(request)
    return role_at_least(role, minimum)


def http_request(request):
    """The Django request behind a DRF request (attributes set on it reach the middleware)."""
    return getattr(request, "_request", request)


def _platform_membership(request, org_slug: str, platform: str) -> Membership:
    organization = Organization.objects.select_related("saml_config").filter(slug=org_slug).first()
    if organization is None:
        raise exceptions.NotFound("Organización no encontrada.")
    role = Role.OWNER if platform == PLATFORM_ADMIN else Role.VIEWER
    membership = Membership(organization=organization, user=request.user, role=role)
    membership.created_at = organization.created_at
    return membership


def _audit_supervisor_access(request, membership: Membership) -> None:
    """A Pattern supervisor opening an organization they are not a member of: audited once per session."""
    session = getattr(request, "session", None)
    if session is None:
        return
    seen = [int(v) for v in session.get(SUPERVISED_ORGS_SESSION_KEY, []) if str(v).isdigit()]
    if membership.organization_id in seen:
        return
    from access import audit

    audit.log(request, membership.organization, "platform.supervisor_access", target=membership.organization)
    session[SUPERVISED_ORGS_SESSION_KEY] = [*seen, membership.organization_id]


def get_membership(request, org_slug: str, min_role: str = "member") -> Membership:
    """Return the caller's membership. Non-members get 404, insufficient role 403."""
    membership = (
        active_memberships(Membership.objects.select_related("organization", "organization__saml_config"))
        .filter(organization__slug=org_slug, user=request.user)
        .first()
    )
    platform = request_platform_role(request)
    if membership is None:
        if platform is None:
            raise exceptions.NotFound("Organización no encontrada.")
        membership = _platform_membership(request, org_slug, platform)
        if platform == PLATFORM_SUPERVISOR:
            _audit_supervisor_access(request, membership)
    else:
        sso_orgs = session_sso_orgs(request)
        if session_is_sso_only(request) and membership.organization_id not in sso_orgs:
            raise exceptions.NotFound("Organización no encontrada.")
        if (
            platform is None
            and membership.role != Role.OWNER
            and membership.organization_id not in sso_orgs
            and org_requires_sso(membership.organization)
        ):
            raise SsoRequired(membership.organization.slug)
        if platform == PLATFORM_ADMIN:
            membership.role = Role.OWNER  # in memory only: a Pattern admin acts as an owner everywhere
    membership.platform = platform
    # Read by `access.middleware.PlatformAuditMiddleware`: actions of Pattern are always audited.
    http_request(request)._warden_organization = membership.organization
    if membership.role == Role.VIEWER and is_write(request):
        raise exceptions.PermissionDenied(READ_ONLY_DETAIL)
    if not meets_role(request, membership.role, min_role, platform):
        raise exceptions.PermissionDenied("No tienes permiso para realizar esta acción.")
    return membership


def sees_all_projects(membership: Membership) -> bool:
    return (
        getattr(membership, "platform", None) is not None
        or membership.organization.open_membership
        or role_at_least(membership.role, Role.ADMIN)
    )


def visible_projects(membership: Membership) -> QuerySet:
    """Projects of the membership's organization that the member may see."""
    projects = Project.objects.filter(organization_id=membership.organization_id)
    if sees_all_projects(membership):
        return projects
    in_my_teams = TeamMembership.objects.filter(team__projects=OuterRef("pk"), user_id=membership.user_id)
    return projects.filter(Exists(in_my_teams))


def can_see_project(membership: Membership, project: Project) -> bool:
    if project.organization_id != membership.organization_id:
        return False
    return sees_all_projects(membership) or visible_projects(membership).filter(pk=project.pk).exists()


def get_project(request, org_slug: str, project_slug: str, min_role: str = "member") -> tuple[Membership, Project]:
    membership = get_membership(request, org_slug)
    project = visible_projects(membership).filter(slug=project_slug).first()
    if project is None:
        raise exceptions.NotFound("Proyecto no encontrado.")
    if not meets_role(request, membership.role, min_role, membership.platform):
        raise exceptions.PermissionDenied("No tienes permiso para realizar esta acción.")
    return membership, project


# --- query params -----------------------------------------------------------------------------


def int_param(request, name: str, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    raw = request.query_params.get(name)
    try:
        value = int(raw) if raw not in (None, "") else default
    except ValueError:
        raise bad_request(f"Parámetro `{name}` inválido.") from None
    value = max(minimum, value)
    return min(value, maximum) if maximum is not None else value


def paginate(request, total: int, default_limit: int = 25, max_limit: int = 100) -> tuple[int, int, int, int]:
    """Return (page, limit, offset, pages)."""
    limit = int_param(request, "limit", default_limit, 1, max_limit)
    pages = max(1, math.ceil(total / limit))
    page = int_param(request, "page", 1, 1)
    return page, limit, (page - 1) * limit, pages
