from django.db import transaction
from django.db.models import Q

from alerts.services import create_default_rules

from .models import Membership, Project, ProjectKey, Role


@transaction.atomic
def create_project(organization, name: str, platform: str) -> Project:
    """Create a project with its "Default" client key and the default alert rule."""
    project = Project.objects.create(organization=organization, name=name, platform=platform)
    ProjectKey.objects.create(project=project, label="Default")
    create_default_rules(project)
    return project


def members_with_project_access(project):
    """Memberships of the project's organization that can see the project (see `warden.api.visible_projects`)."""
    memberships = Membership.objects.filter(organization_id=project.organization_id)
    if project.organization.open_membership:
        return memberships
    return memberships.filter(
        Q(role__in=[Role.ADMIN, Role.OWNER]) | Q(user__team_memberships__team__projects=project)
    ).distinct()


# --- people of an organization: members plus Pattern (platform roles) -------------------------
#
# Pattern admins and supervisors are not members (see access.platform) but can be picked as alert / notification
# recipients in every organization; Pattern admins can also be assigned issues and own monitors (supervisors are
# read-only, so they are never assignees). Teams stay member-only.


def platform_user_ids(roles=("admin", "supervisor")) -> set[int]:
    from access.models import PlatformRole

    return set(
        PlatformRole.objects.filter(role__in=list(roles), user__is_active=True).values_list("user_id", flat=True)
    )


def recipient_user_ids(organization) -> set[int]:
    """Users that may be picked as recipients in this organization: members and Pattern people."""
    from django.utils import timezone

    members = organization.memberships.exclude(expires_at__lte=timezone.now())
    return set(members.values_list("user_id", flat=True)) | platform_user_ids()


def assignable_user(organization, value):
    """`assignedTo` / owner value (user id or email) -> a member or a Pattern admin of the platform; None when
    it is neither."""
    from accounts.models import User

    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        user = User.objects.filter(pk=int(value), is_active=True).first()
    elif isinstance(value, str) and "@" in value:
        user = User.objects.filter(email__iexact=value.strip(), is_active=True).first()
    else:
        return None
    if user is None:
        return None
    from django.utils import timezone

    member = organization.memberships.filter(user=user).exclude(expires_at__lte=timezone.now()).exists()
    if member or user.pk in platform_user_ids(("admin",)):
        return user
    return None


def recipient_emails(organization, user_ids) -> list[str]:
    """Emails of the given users that are still members of the organization or Pattern people (active)."""
    from accounts.models import User

    allowed = recipient_user_ids(organization) & {i for i in user_ids if isinstance(i, int)}
    rows = User.objects.filter(pk__in=allowed, is_active=True).values_list("email", flat=True)
    return sorted({e.lower() for e in rows if e})
