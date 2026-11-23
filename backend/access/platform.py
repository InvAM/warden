"""Platform roles: Pattern runs Warden and keeps access to every organization.

- `admin` (Pattern Admin): acts as an owner in every organization and alone does the reserved actions (delete an
  organization or project, purge or delete ingested data, go below the retention minimum, manage platform seats).
- `supervisor` (Pattern Supervisor): reads every organization and project (follow-up and validation), never writes.
- `manager` (Gestor de plataforma): data-blind administration. Manages organizations, people, projects, policies and
  transfers through the platform panel (`/api/platform/...`) and gets no access to the data of any organization:
  `data_platform_role()` ignores it, so `get_membership` answers 404 unless the person is a real member.

Platform access is not a `Membership`: `warden.api.get_membership` builds an unsaved one on the fly, so
organization owners cannot see it as editable or remove it. Grant it with `manage.py warden_platform_role`.
"""

from rest_framework import exceptions

from .models import PlatformRole, PlatformRoleName

ADMIN = PlatformRoleName.ADMIN
SUPERVISOR = PlatformRoleName.SUPERVISOR
MANAGER = PlatformRoleName.MANAGER

# Platform roles that reach the data of every organization (the manager is data-blind).
DATA_ROLES = (ADMIN, SUPERVISOR)
# Platform roles that administer organizations, people and projects through the platform panel.
ADMIN_ROLES = (ADMIN, MANAGER)

_CACHE_ATTR = "_warden_platform_role"


def platform_role(user) -> str | None:
    """The user's platform role ("admin" / "supervisor") or None. Cached on the user object."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if not hasattr(user, _CACHE_ATTR):
        role = PlatformRole.objects.filter(user_id=user.pk).values_list("role", flat=True).first()
        setattr(user, _CACHE_ATTR, role)
    return getattr(user, _CACHE_ATTR)


def forget(user) -> None:
    if hasattr(user, _CACHE_ATTR):
        delattr(user, _CACHE_ATTR)


def is_platform_admin(user) -> bool:
    return platform_role(user) == ADMIN


def data_platform_role(user) -> str | None:
    """The platform role that reaches organization data ("admin" / "supervisor"), or None (also for a manager,
    who administers without seeing data)."""
    role = platform_role(user)
    return role if role in DATA_ROLES else None


def can_administer(user) -> bool:
    """Pattern admins and platform managers run the platform panel (organizations, people, projects)."""
    return platform_role(user) in ADMIN_ROLES


class ReservedToPattern(exceptions.PermissionDenied):
    default_code = "reserved_to_platform"

    def __init__(self, what: str):
        super().__init__(f"Solo Pattern (administrador de la plataforma) puede {what}.")
        self.extra = {"code": "reserved_to_platform"}


def require_platform_admin(request, what: str) -> None:
    """Reserved actions: only a Pattern admin may `what` (e.g. "eliminar proyectos")."""
    if not is_platform_admin(getattr(request, "user", None)):
        raise ReservedToPattern(what)


def retention_minimum(organization, default_days: int) -> int:
    """Lowest retention (days) the organization may set for a data kind whose default is `default_days`."""
    minimum = organization.min_retention_days
    return default_days if minimum is None else minimum


def check_retention(request, organization, days: int | None, default_days: int, label: str) -> None:
    """Refuse (to anyone but a Pattern admin) a retention below the organization's minimum. `days` None means
    the default, which is always allowed."""
    if days is None or is_platform_admin(getattr(request, "user", None)):
        return
    minimum = retention_minimum(organization, default_days)
    if days < minimum:
        raise exceptions.ValidationError(
            {
                "detail": [
                    f"La retención de {label} no puede ser menor a {minimum} días: es el mínimo que fija Pattern "
                    "para poder revisar los datos."
                ]
            }
        )
