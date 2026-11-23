"""Platform administration panel API (`/api/platform/...`): organizations, people, projects, policies and transfers.

Who: Pattern admins and platform managers (`manager`, data-blind) act; Pattern supervisors read (GET only); anyone
else gets 404. Nothing here returns project data: projects come back with name, slug, platform and creation date
only (no DSN, no keys, no counts of events), transfer previews carry counts only, and the audit view lists
administration actions only.

Pattern seats (`platformManaged`): admins and managers manage them (they run the platform); platform roles are
granted with `manage.py warden_platform_role` only.
"""

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from issues.models import Issue
from orgs.models import DOMAIN_JOIN_ROLES, PLATFORMS, Invitation, Membership, Organization, Project, Role
from orgs.services import create_project
from orgs.views import (
    InvitationSerializer,
    MemberUpdateSerializer,
    NameSerializer,
    _access_values,
    _audit_access,
    _owner_count,
    client_owners,
    invitation_dict,
    member_dict,
    platform_people,
)
from warden.api import Conflict, bad_request, iso, no_content, paginate

from . import audit
from . import transfer as transfer_service
from .models import AuditLogEntry
from .platform import ADMIN_ROLES, DATA_ROLES, platform_role
from .policy_views import MAX_MIN_RETENTION_DAYS, clean_domains
from .views import audit_entry_dict

READ_ONLY = "Tu acceso a la plataforma es de solo lectura (supervisión)."
GRANT_COMMAND = "manage.py warden_platform_role grant <correo> admin|supervisor|manager"

# Organization audit actions that describe administration (people, projects, policies), never project data.
ADMIN_ACTIONS = {
    "org.create",
    "org.rename",
    "org.delete",
    "org.domains",
    "org.managed_by_pattern",
    "org.min_retention",
    "org.transfer_ownership",
    "member.invite",
    "member.invite_resend",
    "member.add",
    "member.remove",
    "member.leave",
    "member.role",
    "member.access",
    "member.expired",
    "member.domain_join",
    "invitation.cancel",
    "project.create",
    "project.rename",
    "project.delete",
    "project.transfer",
    "project.transfer_in",
    "project.transfer_out",
    "platform.role_grant",
    "platform.role_revoke",
}


def platform(request, write: bool = False) -> str:
    """The caller's platform role; 404 without one, 403 for a write by a read-only (supervisor) role."""
    role = platform_role(request.user)
    if role is None:
        raise exceptions.NotFound("No encontrado.")
    if write and role not in ADMIN_ROLES:
        raise exceptions.PermissionDenied(READ_ONLY)
    return role


def get_org(slug: str) -> Organization:
    organization = Organization.objects.filter(slug=slug).first()
    if organization is None:
        raise exceptions.NotFound("Organización no encontrada.")
    return organization


def admin_project_dict(project: Project) -> dict:
    """What the panel shows of a project: never DSN, keys or data."""
    return {
        "id": project.pk,
        "slug": project.slug,
        "name": project.name,
        "platform": project.platform,
        "createdAt": iso(project.created_at),
    }


def _owners(organization) -> list[dict]:
    return [
        {"email": m.user.email, "name": m.user.display_name}
        for m in client_owners(organization).select_related("user").order_by("created_at")
    ]


def org_dict(o: Organization, role: str, last_activity=None, owners=None) -> dict:
    return {
        "id": o.pk,
        "slug": o.slug,
        "name": o.name,
        "createdAt": iso(o.created_at),
        "managedByPattern": o.managed_by_pattern,
        "minRetentionDays": o.min_retention_days,
        "allowedDomains": list(o.allowed_domains or []),
        "domainDefaultRole": o.domain_default_role,
        "owners": owners if owners is not None else _owners(o),
        "memberCount": getattr(o, "member_count", None),
        "projectCount": getattr(o, "project_count", None),
        "invitationCount": getattr(o, "invitation_count", None),
        # When something last arrived: only for the roles that see data (a manager is data-blind).
        "lastActivity": iso(last_activity) if role in DATA_ROLES else None,
    }


def _annotated():
    return Organization.objects.annotate(
        member_count=Count("memberships", distinct=True),
        project_count=Count("projects", distinct=True),
        invitation_count=Count("invitations", distinct=True),
    )


class OrgCreateSerializer(NameSerializer):
    ownerEmail = serializers.EmailField(required=False, allow_blank=True)  # noqa: N815


class OrganizationsView(APIView):
    def get(self, request):
        role = platform(request)
        orgs = _annotated().order_by("name")
        last = {}
        if role in DATA_ROLES:
            last = dict(
                Issue.objects.values("project__organization_id")
                .annotate(last=Max("last_seen"))
                .values_list("project__organization_id", "last")
            )
        owners: dict[int, list[dict]] = {}
        active = Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
        rows = (
            Membership.objects.filter(active, role=Role.OWNER, is_external=False, platform_managed=False)
            .select_related("user")
            .order_by("created_at")
        )
        for m in rows:
            owners.setdefault(m.organization_id, []).append({"email": m.user.email, "name": m.user.display_name})
        return Response([org_dict(o, role, last.get(o.pk), owners.get(o.pk, [])) for o in orgs])

    def post(self, request):
        role = platform(request, write=True)
        serializer = OrgCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        owner_email = (serializer.validated_data.get("ownerEmail") or "").strip().lower()
        with transaction.atomic():
            organization = Organization.objects.create(name=serializer.validated_data["name"])
            audit.log(request, organization, "org.create", target=organization)
            if owner_email:
                _invite(request, organization, owner_email, Role.OWNER, {})
        organization = _annotated().get(pk=organization.pk)
        return Response(org_dict(organization, role), status=status.HTTP_201_CREATED)


class OrganizationDetailView(APIView):
    def get(self, request, org):
        role = platform(request)
        organization = _annotated().filter(slug=org).first()
        if organization is None:
            raise exceptions.NotFound("Organización no encontrada.")
        last = None
        if role in DATA_ROLES:
            last = Issue.objects.filter(project__organization=organization).aggregate(m=Max("last_seen"))["m"]
        return Response(org_dict(organization, role, last))

    def patch(self, request, org):
        role = platform(request, write=True)
        organization = get_org(org)
        serializer = NameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        old = organization.name
        organization.name = serializer.validated_data["name"]
        organization.save(update_fields=["name"])
        if old != organization.name:
            audit.log(
                request, organization, "org.rename", target=organization, data={"from": old, "to": organization.name}
            )
        return Response(org_dict(_annotated().get(pk=organization.pk), role))


# --- people -----------------------------------------------------------------------------------


def _invite(request, organization, email: str, role: str, access: dict):
    """Add an existing user as a member, or leave an invitation. An invitation lets that email sign in whatever its
    domain (it skips the global and the organization's domain gates)."""
    user = User.objects.filter(email=email).first()
    if user is not None:
        if organization.memberships.filter(user=user).exists():
            raise Conflict("Esa persona ya es miembro de la organización.")
        member = Membership.objects.create(organization=organization, user=user, role=role, **access)
        Invitation.objects.filter(organization=organization, email=email).delete()
        audit.log(request, organization, "member.add", target=user, data={"role": role, **_audit_access(access)})
        return member, None
    if organization.invitations.filter(email=email).exists():
        raise Conflict("Ya existe una invitación pendiente para ese correo.")
    invitation = Invitation.objects.create(
        organization=organization, email=email, role=role, invited_by=request.user, **access
    )
    audit.log(request, organization, "member.invite", target=invitation, data={"role": role, **_audit_access(access)})
    transaction.on_commit(lambda: _send_invitation(organization, email))
    return None, invitation


def _send_invitation(organization, email: str) -> None:
    url = settings.WARDEN_PUBLIC_URL.rstrip("/")
    body = (
        f"Te invitaron a la organización «{organization.name}» en Warden.\n\n"
        f"Entra con este correo ({email}) en {url}/login: con Google, con el SSO de tu empresa o con un enlace al "
        "correo.\n"
    )
    try:
        EmailMessage(f"Invitación a {organization.name} en Warden", body, settings.DEFAULT_FROM_EMAIL, [email]).send()
    except Exception:  # noqa: BLE001 - the invitation exists; the panel can resend it
        import logging

        logging.getLogger(__name__).exception("invitation email to %s failed", email)


class MembersView(APIView):
    def get(self, request, org):
        platform(request)
        organization = get_org(org)
        members = organization.memberships.select_related("user").order_by("created_at", "id")
        invitations = organization.invitations.order_by("created_at", "id")
        return Response(
            {"members": [member_dict(m) for m in members], "invitations": [invitation_dict(i) for i in invitations]}
        )


class InvitationsView(APIView):
    def post(self, request, org):
        platform(request, write=True)
        organization = get_org(org)
        serializer = InvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        access = _access_values(serializer.validated_data)
        with transaction.atomic():
            member, invitation = _invite(request, organization, email, serializer.validated_data["role"], access)
        if member is not None:
            return Response({"member": member_dict(member)}, status=status.HTTP_201_CREATED)
        return Response({"invitation": invitation_dict(invitation)}, status=status.HTTP_201_CREATED)


class InvitationDetailView(APIView):
    def _get(self, request, org, email):
        platform(request, write=True)
        organization = get_org(org)
        invitation = organization.invitations.filter(email=email.strip().lower()).first()
        if invitation is None:
            raise exceptions.NotFound("Invitación no encontrada.")
        return organization, invitation

    def delete(self, request, org, email):
        organization, invitation = self._get(request, org, email)
        audit.log(request, organization, "invitation.cancel", target=invitation, data={"role": invitation.role})
        invitation.delete()
        return no_content()

    def post(self, request, org, email):
        """Resend the invitation email."""
        organization, invitation = self._get(request, org, email)
        audit.log(request, organization, "member.invite_resend", target=invitation, data={"role": invitation.role})
        transaction.on_commit(lambda: _send_invitation(organization, invitation.email))
        return Response(invitation_dict(invitation))


class MemberDetailView(APIView):
    def _target(self, organization, user_id) -> Membership:
        target = organization.memberships.select_related("user").filter(user_id=user_id).first()
        if target is None:
            raise exceptions.NotFound("Miembro no encontrado.")
        return target

    def patch(self, request, org, user_id):
        platform(request, write=True)
        organization = get_org(org)
        serializer = MemberUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_role = serializer.validated_data.get("role")
        access = _access_values(serializer.validated_data)
        with transaction.atomic():
            target = self._target(organization, user_id)
            client_owner = target.role == Role.OWNER and not target.is_external and not target.platform_managed
            if new_role is not None and new_role != target.role:
                if client_owner and new_role != Role.OWNER and _owner_count(organization) <= 1:
                    raise bad_request("La organización debe tener al menos un owner del cliente.")
                data = {"from": target.role, "to": new_role}
                target.role = new_role
                target.save(update_fields=["role"])
                audit.log(request, organization, "member.role", target=target, data=data)
            changes = {field: value for field, value in access.items() if getattr(target, field) != value}
            if changes:
                leaves = changes.get("is_external") or changes.get("platform_managed") or changes.get("expires_at")
                if client_owner and leaves and _owner_count(organization) <= 1:
                    raise bad_request("La organización debe tener al menos un owner del cliente.")
                for field, value in changes.items():
                    setattr(target, field, value)
                target.save(update_fields=list(changes))
                audit.log(request, organization, "member.access", target=target, data=_audit_access(changes))
        return Response(member_dict(target))

    def delete(self, request, org, user_id):
        platform(request, write=True)
        organization = get_org(org)
        with transaction.atomic():
            target = self._target(organization, user_id)
            client_owner = target.role == Role.OWNER and not target.is_external and not target.platform_managed
            if client_owner and _owner_count(organization) <= 1:
                raise bad_request("El último owner del cliente no puede quitarse.")
            audit.log(request, organization, "member.remove", target=target, data={"role": target.role})
            target.delete()
        return no_content()


# --- projects, transfers, policy --------------------------------------------------------------


class ProjectCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)
    platform = serializers.ChoiceField(choices=PLATFORMS, default="other")


class ProjectsView(APIView):
    def get(self, request, org):
        platform(request)
        organization = get_org(org)
        return Response([admin_project_dict(p) for p in organization.projects.order_by("name", "id")])

    def post(self, request, org):
        platform(request, write=True)
        organization = get_org(org)
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = create_project(organization, serializer.validated_data["name"], serializer.validated_data["platform"])
        audit.log(request, organization, "project.create", target=project, data={"platform": project.platform})
        # No DSN or key material: the organization's own people see it in the project settings.
        return Response(admin_project_dict(project), status=status.HTTP_201_CREATED)


def _project(org: str, project: str) -> Project:
    obj = Project.objects.select_related("organization").filter(organization__slug=org, slug=project).first()
    if obj is None:
        raise exceptions.NotFound("Proyecto no encontrado.")
    return obj


def _transfer_error(error: transfer_service.TransferError):
    exc = (
        Conflict(error.message)
        if error.code == "slug_taken"
        else exceptions.ValidationError({"detail": [error.message]})
    )
    exc.extra = {"code": error.code}
    raise exc


class TransferPreviewView(APIView):
    def get(self, request, org, project):
        platform(request, write=True)
        target = get_org(request.query_params.get("targetOrg") or "")
        try:
            return Response(
                transfer_service.preview(_project(org, project), target, request.query_params.get("slug") or None)
            )
        except transfer_service.TransferError as error:
            _transfer_error(error)


class TransferSerializer(serializers.Serializer):
    targetOrg = serializers.CharField(max_length=50)  # noqa: N815
    confirm = serializers.CharField(max_length=50)
    slug = serializers.CharField(max_length=50, required=False, allow_blank=True)


class TransferView(APIView):
    def post(self, request, org, project):
        platform(request, write=True)
        project_obj = _project(org, project)
        serializer = TransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["confirm"].strip() != project_obj.slug:
            raise bad_request(f"Para confirmar escribe el identificador del proyecto: {project_obj.slug}")
        target = get_org(data["targetOrg"])
        try:
            return Response(transfer_service.transfer(project_obj, target, data.get("slug") or None, request=request))
        except transfer_service.TransferError as error:
            _transfer_error(error)


class PolicySerializer(serializers.Serializer):
    allowedDomains = serializers.ListField(child=serializers.CharField(max_length=253), required=False)  # noqa: N815
    domainDefaultRole = serializers.ChoiceField(choices=[r for r, _ in DOMAIN_JOIN_ROLES], required=False)  # noqa: N815
    managedByPattern = serializers.BooleanField(required=False)  # noqa: N815
    minRetentionDays = serializers.IntegerField(  # noqa: N815
        min_value=1, max_value=MAX_MIN_RETENTION_DAYS, allow_null=True, required=False
    )


def policy_dict(o: Organization) -> dict:
    return {
        "allowedDomains": list(o.allowed_domains or []),
        "domainDefaultRole": o.domain_default_role,
        "managedByPattern": o.managed_by_pattern,
        "minRetentionDays": o.min_retention_days,
    }


class PolicyView(APIView):
    def get(self, request, org):
        platform(request)
        return Response(policy_dict(get_org(org)))

    def put(self, request, org):
        platform(request, write=True)
        organization = get_org(org)
        serializer = PolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            changed = {}
            if "allowedDomains" in data:
                domains = clean_domains(data["allowedDomains"])
                if domains != list(organization.allowed_domains or []):
                    organization.allowed_domains = domains
                    changed["allowedDomains"] = domains
            if "domainDefaultRole" in data and data["domainDefaultRole"] != organization.domain_default_role:
                organization.domain_default_role = data["domainDefaultRole"]
                changed["domainDefaultRole"] = organization.domain_default_role
            if changed:
                organization.save(update_fields=["allowed_domains", "domain_default_role"])
                audit.log(request, organization, "org.domains", target=organization, data=changed)
            if "managedByPattern" in data and data["managedByPattern"] != organization.managed_by_pattern:
                organization.managed_by_pattern = data["managedByPattern"]
                organization.save(update_fields=["managed_by_pattern"])
                value = {"managedByPattern": organization.managed_by_pattern}
                audit.log(request, organization, "org.managed_by_pattern", target=organization, data=value)
            if "minRetentionDays" in data and data["minRetentionDays"] != organization.min_retention_days:
                value = {"from": organization.min_retention_days, "to": data["minRetentionDays"]}
                organization.min_retention_days = data["minRetentionDays"]
                organization.save(update_fields=["min_retention_days"])
                audit.log(request, organization, "org.min_retention", target=organization, data=value)
        return Response(policy_dict(organization))


# --- people with platform roles, administration audit -----------------------------------------


class PeopleView(APIView):
    def get(self, request):
        platform(request)
        return Response({"people": platform_people(), "grantCommand": GRANT_COMMAND})


class AdminAuditView(APIView):
    def get(self, request):
        platform(request)
        entries = AuditLogEntry.objects.filter(
            Q(organization__isnull=True) | Q(action__in=ADMIN_ACTIONS)
        ).select_related("actor", "organization")
        total = entries.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50, max_limit=200)
        rows = entries.order_by("-created_at", "-id")[offset : offset + limit]
        results = [
            {
                **audit_entry_dict(e),
                "organization": {"slug": e.organization.slug, "name": e.organization.name} if e.organization else None,
            }
            for e in rows
        ]
        return Response({"results": results, "total": total, "page": page, "pages": pages})
