from django.conf import settings
from django.db import transaction
from django.db.models import Count, Max, Min
from django.utils import timezone
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.models import PlatformRole
from access.platform import ADMIN as PLATFORM_ADMIN
from access.platform import is_platform_admin, require_platform_admin
from accounts.models import User
from issues.models import Event, Issue, IssueStatus
from issues.stats import hourly_series
from warden.api import (
    Conflict,
    bad_request,
    get_membership,
    get_project,
    iso,
    no_content,
    user_organizations,
    visible_projects,
)

from .models import PLATFORMS, Invitation, Membership, Organization, Project, ProjectKey, Role
from .services import create_project

# --- serializers (output) ---------------------------------------------------------------------


def org_summary(org: Organization, role: str, platform: str | None = None) -> dict:
    return {
        "slug": org.slug,
        "name": org.name,
        "role": role,
        # The caller's platform role ("admin" / "supervisor"): Pattern's access, not a membership.
        "platform": platform,
        "managedByPattern": org.managed_by_pattern,
    }


def _access_fields(row) -> dict:
    """External / platform-managed flags of a membership or an invitation."""
    return {
        "isExternal": row.is_external,
        "provider": row.provider or None,
        "expiresAt": iso(row.expires_at),
        "platformManaged": row.platform_managed,
    }


def member_dict(membership: Membership) -> dict:
    user = membership.user
    return {
        "userId": user.pk,
        "email": user.email,
        "name": user.display_name,
        "picture": user.picture or None,
        "role": membership.role,
        "joinedAt": iso(membership.created_at),
        **_access_fields(membership),
        "expired": membership.expires_at is not None and membership.expires_at <= timezone.now(),
    }


def invitation_dict(invitation: Invitation) -> dict:
    return {
        "email": invitation.email,
        "role": invitation.role,
        "createdAt": iso(invitation.created_at),
        **_access_fields(invitation),
    }


def platform_people() -> list[dict]:
    """People with a platform role (Pattern): listed read-only in every organization managed by Pattern."""
    rows = PlatformRole.objects.select_related("user").filter(user__is_active=True).order_by("role", "user__email")
    return [
        {
            "userId": row.user_id,
            "email": row.user.email,
            "name": row.user.display_name,
            "picture": row.user.picture or None,
            "platformRole": row.role,
        }
        for row in rows
    ]


def project_summaries(projects: list[Project]) -> list[dict]:
    ids = [p.pk for p in projects]
    unresolved = dict(
        Issue.objects.filter(project_id__in=ids, status=IssueStatus.UNRESOLVED)
        .values("project_id")
        .annotate(n=Count("id"))
        .values_list("project_id", "n")
    )
    series = hourly_series(Event.objects.filter(project_id__in=ids), "project_id")
    out = []
    for project in projects:
        project_series = series.get(project.pk, [0] * 24)
        out.append(
            {
                "id": project.pk,
                "slug": project.slug,
                "name": project.name,
                "platform": project.platform,
                "createdAt": iso(project.created_at),
                "unresolvedCount": unresolved.get(project.pk, 0),
                "events24h": sum(project_series),
                "series24h": project_series,
            }
        )
    return out


def project_detail(project: Project) -> dict:
    data = project_summaries([project])[0]
    key = project.keys.filter(active=True).order_by("created_at", "id").first()
    data["dsn"] = key.dsn if key else None
    data["rateLimitPerMinute"] = project.rate_limit_per_minute
    data["defaultRateLimitPerMinute"] = settings.WARDEN_DEFAULT_RATE_LIMIT
    return data


def key_dict(key: ProjectKey) -> dict:
    return {
        "id": key.pk,
        "label": key.label,
        "publicKey": key.public_key,
        "dsn": key.dsn,
        "active": key.active,
        "createdAt": iso(key.created_at),
    }


# --- input serializers ------------------------------------------------------------------------


class NameSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)


class OrgCreateSerializer(NameSerializer):
    ownerEmail = serializers.EmailField(required=False)  # noqa: N815 (API field name)


class AccessFieldsSerializer(serializers.Serializer):
    """Optional external-access fields of an invitation or a membership."""

    isExternal = serializers.BooleanField(required=False, source="is_external")  # noqa: N815
    provider = serializers.CharField(max_length=64, required=False, allow_blank=True, allow_null=True)
    expiresAt = serializers.DateTimeField(required=False, allow_null=True, source="expires_at")  # noqa: N815
    platformManaged = serializers.BooleanField(required=False, source="platform_managed")  # noqa: N815

    def validate_expiresAt(self, value):  # noqa: N802
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError("La fecha de vencimiento debe estar en el futuro.")
        return value


class InvitationSerializer(AccessFieldsSerializer):
    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=Role.values, default=Role.MEMBER)


class MemberUpdateSerializer(AccessFieldsSerializer):
    role = serializers.ChoiceField(choices=Role.values, required=False)


class TransferOwnershipSerializer(serializers.Serializer):
    userId = serializers.IntegerField()  # noqa: N815 (API field name)


class ProjectCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)
    platform = serializers.ChoiceField(choices=PLATFORMS, default="other")


class ProjectUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True, required=False)
    platform = serializers.ChoiceField(choices=PLATFORMS, required=False)
    rateLimitPerMinute = serializers.IntegerField(  # noqa: N815 (API field name)
        min_value=0, max_value=1_000_000, allow_null=True, required=False, source="rate_limit_per_minute"
    )


class KeyCreateSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=64, trim_whitespace=True, required=False, default="Default")


class KeyUpdateSerializer(serializers.Serializer):
    label = serializers.CharField(max_length=64, trim_whitespace=True, required=False)
    active = serializers.BooleanField(required=False)


# --- external access (people from outside the client, Pattern seats) -------------------------

ACCESS_FIELDS = ("is_external", "provider", "expires_at", "platform_managed")
PROTECTED_SEAT = "Este acceso lo administra Pattern: solo un administrador de la plataforma puede cambiarlo."


def _access_values(validated: dict) -> dict:
    values = {field: validated[field] for field in ACCESS_FIELDS if field in validated}
    if "provider" in values:
        values["provider"] = (values["provider"] or "").strip()
    return values


def _check_platform_managed(request, values: dict) -> None:
    if values.get("platform_managed") and not is_platform_admin(request.user):
        raise exceptions.PermissionDenied("Solo Pattern (administrador de la plataforma) asigna accesos de Pattern.")


def _audit_access(values: dict) -> dict:
    out = {}
    names = (("is_external", "isExternal"), ("provider", "provider"), ("platform_managed", "platformManaged"))
    for field, name in names:
        if field in values:
            out[name] = values[field]
    if "expires_at" in values:
        out["expiresAt"] = iso(values["expires_at"])
    return out


def client_owners(organization):
    """Owners that belong to the client: not external, not platform-managed, not expired."""
    return organization.memberships.filter(role=Role.OWNER, is_external=False, platform_managed=False).exclude(
        expires_at__lte=timezone.now()
    )


def _owner_count(organization) -> int:
    return client_owners(organization).count()


def _is_client_owner(membership: Membership) -> bool:
    return membership.role == Role.OWNER and not membership.is_external and not membership.platform_managed


def _add_member_or_invite(request, organization, email: str, role: str, access: dict):
    """Add an existing user as a member, or leave an invitation for the email. Returns (member, invitation)."""
    user = User.objects.filter(email=email).first()
    if user is not None:
        if organization.memberships.filter(user=user).exists():
            raise Conflict("Esa persona ya es miembro de la organización.")
        new_member = Membership.objects.create(organization=organization, user=user, role=role, **access)
        Invitation.objects.filter(organization=organization, email=email).delete()
        audit.log(request, organization, "member.add", target=user, data={"role": role, **_audit_access(access)})
        return new_member, None
    if organization.invitations.filter(email=email).exists():
        raise Conflict("Ya existe una invitación pendiente para ese correo.")
    invitation = Invitation.objects.create(
        organization=organization, email=email, role=role, invited_by=request.user, **access
    )
    data = {"role": role, **_audit_access(access)}
    audit.log(request, organization, "member.invite", target=invitation, data=data)
    return None, invitation


# --- organizations ----------------------------------------------------------------------------


class OrgListView(APIView):
    def get(self, request):
        return Response([org_summary(org, role, platform) for org, role, platform in user_organizations(request)])

    def post(self, request):
        """Pattern admins create organizations (and may name the first owner with `ownerEmail`). With
        `WARDEN_OPEN_ORG_CREATION` (local development) anyone can, and becomes its owner."""
        platform_admin = is_platform_admin(request.user)
        if not platform_admin and not settings.WARDEN_OPEN_ORG_CREATION:
            raise exceptions.PermissionDenied("Las organizaciones las crea Pattern. Pide que te inviten a la tuya.")
        serializer = OrgCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        owner_email = (serializer.validated_data.get("ownerEmail") or "").strip().lower()
        with transaction.atomic():
            org = Organization.objects.create(name=serializer.validated_data["name"])
            if not platform_admin:
                Membership.objects.create(organization=org, user=request.user, role=Role.OWNER)
            audit.log(request, org, "org.create", target=org)
            if owner_email:
                _add_member_or_invite(request, org, owner_email, Role.OWNER, {})
        platform = PLATFORM_ADMIN if platform_admin else None
        return Response(org_summary(org, Role.OWNER, platform), status=status.HTTP_201_CREATED)


class OrgDetailView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        return Response(org_summary(membership.organization, membership.role, membership.platform))

    def patch(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = NameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = membership.organization
        old_name = organization.name
        organization.name = serializer.validated_data["name"]
        organization.save(update_fields=["name"])
        if old_name != organization.name:
            data = {"from": old_name, "to": organization.name}
            audit.log(request, organization, "org.rename", target=organization, data=data)
        return Response(org_summary(organization, membership.role, membership.platform))

    def delete(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        require_platform_admin(request, "eliminar organizaciones")
        organization = membership.organization
        # Logged at platform level: the organization's own audit log goes away with it.
        target = ("organization", organization.pk, organization.name)
        audit.log(request, None, "org.delete", target=target, data={"slug": organization.slug})
        organization.delete()
        return no_content()


class MembersView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        organization = membership.organization
        members = organization.memberships.select_related("user").order_by("created_at", "id")
        invitations = organization.invitations.order_by("created_at", "id")
        return Response(
            {
                "members": [member_dict(m) for m in members],
                "invitations": [invitation_dict(i) for i in invitations],
                # Pattern's platform access: read-only here, it is not a membership of this organization.
                "platform": platform_people() if organization.managed_by_pattern else [],
                "managedByPattern": organization.managed_by_pattern,
            }
        )


class InvitationsView(APIView):
    def post(self, request, org):
        """Invite anyone by email: an explicit invitation skips the global email-domain gate."""
        membership = get_membership(request, org, Role.ADMIN)
        serializer = InvitationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        role = serializer.validated_data["role"]
        access = _access_values(serializer.validated_data)
        _check_platform_managed(request, access)
        if role == Role.OWNER and membership.role != Role.OWNER:
            raise exceptions.PermissionDenied("Solo un owner puede invitar a otros owners.")
        with transaction.atomic():
            member, invitation = _add_member_or_invite(request, membership.organization, email, role, access)
        if member is not None:
            return Response({"member": member_dict(member)}, status=status.HTTP_201_CREATED)
        return Response({"invitation": invitation_dict(invitation)}, status=status.HTTP_201_CREATED)


class InvitationDetailView(APIView):
    def delete(self, request, org, email):
        membership = get_membership(request, org, Role.ADMIN)
        invitation = membership.organization.invitations.filter(email=email.strip().lower()).first()
        if invitation is None:
            raise exceptions.NotFound("Invitación no encontrada.")
        if invitation.role == Role.OWNER and membership.role != Role.OWNER:
            raise exceptions.PermissionDenied("Solo un owner puede cancelar invitaciones de owners.")
        if invitation.platform_managed and not is_platform_admin(request.user):
            raise exceptions.PermissionDenied(PROTECTED_SEAT)
        audit.log(
            request, membership.organization, "invitation.cancel", target=invitation, data={"role": invitation.role}
        )
        invitation.delete()
        return no_content()


class MemberDetailView(APIView):
    def _target(self, membership, user_id) -> Membership:
        target = membership.organization.memberships.select_related("user").filter(user_id=user_id).first()
        if target is None:
            raise exceptions.NotFound("Miembro no encontrado.")
        return target

    def patch(self, request, org, user_id):
        """Change the role and/or the external-access fields. Pattern seats (`platformManaged`) only change
        through a Pattern admin."""
        membership = get_membership(request, org, Role.ADMIN)
        serializer = MemberUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_role = serializer.validated_data.get("role")
        access = _access_values(serializer.validated_data)
        _check_platform_managed(request, access)
        with transaction.atomic():
            target = self._target(membership, user_id)
            if target.platform_managed and not is_platform_admin(request.user):
                raise exceptions.PermissionDenied(PROTECTED_SEAT)
            if new_role is not None:
                self._change_role(request, membership, target, new_role)
            self._change_access(request, membership, target, access)
        return Response(member_dict(target))

    def _change_role(self, request, membership, target, new_role) -> None:
        if (target.role == Role.OWNER or new_role == Role.OWNER) and membership.role != Role.OWNER:
            raise exceptions.PermissionDenied("Solo un owner puede cambiar el rol de owner.")
        if _is_client_owner(target) and new_role != Role.OWNER and _owner_count(membership.organization) <= 1:
            raise bad_request("La organización debe tener al menos un owner del cliente.")
        if target.role != new_role:
            old_role = target.role
            target.role = new_role
            target.save(update_fields=["role"])
            data = {"from": old_role, "to": new_role}
            audit.log(request, membership.organization, "member.role", target=target, data=data)

    def _change_access(self, request, membership, target, access: dict) -> None:
        changes = {field: value for field, value in access.items() if getattr(target, field) != value}
        if not changes:
            return
        if target.role == Role.OWNER and membership.role != Role.OWNER:
            raise exceptions.PermissionDenied("Solo un owner puede cambiar el acceso de un owner.")
        # An expiry date also takes the owner out of the client's owners once it passes.
        leaves_client = (
            changes.get("is_external") or changes.get("platform_managed") or changes.get("expires_at") is not None
        )
        if _is_client_owner(target) and leaves_client and _owner_count(membership.organization) <= 1:
            raise bad_request("La organización debe tener al menos un owner del cliente.")
        for field, value in changes.items():
            setattr(target, field, value)
        target.save(update_fields=list(changes))
        audit.log(request, membership.organization, "member.access", target=target, data=_audit_access(changes))

    def delete(self, request, org, user_id):
        membership = get_membership(request, org)
        is_self = membership.user_id == int(user_id)
        if not is_self and membership.role not in (Role.ADMIN, Role.OWNER):
            raise exceptions.PermissionDenied("No tienes permiso para quitar miembros.")
        with transaction.atomic():
            target = self._target(membership, user_id)
            if target.platform_managed and not is_platform_admin(request.user):
                raise exceptions.PermissionDenied(PROTECTED_SEAT)
            if target.role == Role.OWNER and not is_self and membership.role != Role.OWNER:
                raise exceptions.PermissionDenied("Solo un owner puede quitar a otro owner.")
            if _is_client_owner(target) and _owner_count(membership.organization) <= 1:
                raise bad_request("El último owner del cliente no puede salir de la organización.")
            action = "member.leave" if is_self else "member.remove"
            audit.log(request, membership.organization, action, target=target, data={"role": target.role})
            target.delete()
        return no_content()


class TransferOwnershipView(APIView):
    """`POST /api/orgs/{org}/transfer-ownership {"userId"}`: an owner hands the organization to another person
    of the client, who becomes owner; the caller stays as admin. Pattern seats are not affected."""

    def post(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        serializer = TransferOwnershipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = membership.organization
        with transaction.atomic():
            target = (
                organization.memberships.select_for_update()
                .select_related("user")
                .filter(user_id=serializer.validated_data["userId"])
                .exclude(expires_at__lte=timezone.now())
                .first()
            )
            if target is None:
                raise exceptions.NotFound("Miembro no encontrado.")
            if target.user_id == request.user.pk:
                raise bad_request("Ya eres owner de la organización.")
            if target.is_external or target.platform_managed:
                raise bad_request("La propiedad solo se transfiere a una persona del cliente (no externa).")
            old_role = target.role
            target.role = Role.OWNER
            target.save(update_fields=["role"])
            caller = organization.memberships.filter(user=request.user, role=Role.OWNER, platform_managed=False)
            caller.update(role=Role.ADMIN)
            data = {"fromRole": old_role}
            audit.log(request, organization, "org.transfer_ownership", target=target, data=data)
        return Response(member_dict(target))


# --- projects ---------------------------------------------------------------------------------


class ProjectListView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        projects = list(visible_projects(membership).order_by("name", "id"))
        return Response(project_summaries(projects))

    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = create_project(
            membership.organization, serializer.validated_data["name"], serializer.validated_data["platform"]
        )
        data = {"platform": project.platform}
        audit.log(request, membership.organization, "project.create", target=project, data=data)
        return Response(project_detail(project), status=status.HTTP_201_CREATED)


PROJECT_AUDIT_ACTIONS = {
    "name": "project.rename",
    "platform": "project.platform",
    "rate_limit_per_minute": "project.rate_limit",
}


class ProjectDetailView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        return Response(project_detail(project_obj))

    def patch(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = ProjectUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields, changes = [], {}
        for field in ("name", "platform", "rate_limit_per_minute"):
            if field in serializer.validated_data:
                old, new = getattr(project_obj, field), serializer.validated_data[field]
                setattr(project_obj, field, new)
                fields.append(field)
                if old != new:
                    changes[field] = {"from": old, "to": new}
        if fields:
            project_obj.save(update_fields=fields)
        for field, data in changes.items():
            audit.log(request, membership.organization, PROJECT_AUDIT_ACTIONS[field], target=project_obj, data=data)
        return Response(project_detail(project_obj))

    def delete(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        require_platform_admin(request, "eliminar proyectos")
        data = {"slug": project_obj.slug}
        audit.log(request, membership.organization, "project.delete", target=project_obj, data=data)
        project_obj.delete()
        return no_content()


class KeyListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        return Response([key_dict(k) for k in project_obj.keys.order_by("created_at", "id")])

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = KeyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        key = ProjectKey.objects.create(project=project_obj, label=serializer.validated_data["label"] or "Default")
        audit.log(request, membership.organization, "key.create", target=key, data=_key_audit(key))
        return Response(key_dict(key), status=status.HTTP_201_CREATED)


def _key_audit(key: ProjectKey) -> dict:
    # Only a prefix of the public key: enough to recognise it.
    return {"project": key.project.slug, "publicKeyPrefix": key.public_key[:8]}


class KeyDetailView(APIView):
    def _key(self, project_obj, key_id) -> ProjectKey:
        key = project_obj.keys.filter(pk=key_id).first()
        if key is None:
            raise exceptions.NotFound("Clave no encontrada.")
        return key

    def patch(self, request, org, project, key_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        key = self._key(project_obj, key_id)
        serializer = KeyUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields, old_label, was_active = [], key.label, key.active
        for field in ("label", "active"):
            if field in serializer.validated_data:
                setattr(key, field, serializer.validated_data[field])
                fields.append(field)
        if fields:
            key.save(update_fields=fields)
        if key.label != old_label:
            data = {**_key_audit(key), "from": old_label, "to": key.label}
            audit.log(request, membership.organization, "key.rename", target=key, data=data)
        if key.active != was_active:
            action = "key.enable" if key.active else "key.disable"
            audit.log(request, membership.organization, action, target=key, data=_key_audit(key))
        return Response(key_dict(key))

    def delete(self, request, org, project, key_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        key = self._key(project_obj, key_id)
        audit.log(request, membership.organization, "key.delete", target=key, data=_key_audit(key))
        key.delete()
        return no_content()


class EnvironmentsView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        names = (
            Event.objects.filter(project=project_obj)
            .exclude(environment="")
            .values_list("environment", flat=True)
            .distinct()
            .order_by("environment")
        )
        return Response(list(names))


class ReleasesView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        rows = (
            Event.objects.filter(project=project_obj)
            .exclude(release="")
            .values("release")
            .annotate(first_seen=Min("timestamp"), last_seen=Max("timestamp"), count=Count("id"))
            .order_by("-last_seen")[:100]
        )
        return Response(
            [
                {
                    "version": row["release"],
                    "firstSeen": iso(row["first_seen"]),
                    "lastSeen": iso(row["last_seen"]),
                    "eventCount": row["count"],
                }
                for row in rows
            ]
        )
