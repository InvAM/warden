"""Web API of the access feature: teams, project access, security settings (open membership, SAML,
SCIM token) and the audit log."""

import hashlib
import secrets

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orgs.models import Membership, Project, Role, Team, TeamMembership, TeamRole, role_at_least
from warden.api import (
    Conflict,
    bad_request,
    get_membership,
    get_project,
    iso,
    no_content,
    paginate,
    visible_projects,
)

from . import audit
from .models import AuditLogEntry, SamlConfig, ScimConfig
from .saml import (
    SamlConfigError,
    certificate_info,
    fetch_idp_metadata,
    normalize_certificates,
    parse_idp_metadata,
    sp_urls,
)

# --- serialization ----------------------------------------------------------------------------


def team_summary(team: Team, my_role: str | None = None) -> dict:
    member_count = team.member_count if hasattr(team, "member_count") else team.memberships.count()
    project_count = team.project_count if hasattr(team, "project_count") else team.projects.count()
    return {
        "id": team.pk,
        "slug": team.slug,
        "name": team.name,
        "externalId": team.external_id or None,
        "memberCount": member_count,
        "projectCount": project_count,
        "createdAt": iso(team.created_at),
        "myRole": my_role,
    }


def team_member_dict(team_membership: TeamMembership, org_roles: dict[int, str]) -> dict:
    user = team_membership.user
    return {
        "userId": user.pk,
        "email": user.email,
        "name": user.display_name,
        "picture": user.picture or None,
        "role": team_membership.role,
        "orgRole": org_roles.get(user.pk),
        "joinedAt": iso(team_membership.created_at),
    }


def project_ref(project: Project) -> dict:
    return {"id": project.pk, "slug": project.slug, "name": project.name, "platform": project.platform}


def _annotated_teams(organization):
    return organization.teams.annotate(
        member_count=Count("memberships", distinct=True), project_count=Count("projects", distinct=True)
    ).order_by("name", "id")


def _my_team_roles(membership: Membership) -> dict[int, str]:
    return dict(
        TeamMembership.objects.filter(team__organization=membership.organization, user=membership.user).values_list(
            "team_id", "role"
        )
    )


def team_detail(team: Team, membership: Membership) -> dict:
    my_roles = _my_team_roles(membership)
    data = team_summary(team, my_roles.get(team.pk))
    org_roles = dict(team.organization.memberships.values_list("user_id", "role"))
    members = team.memberships.select_related("user").order_by("created_at", "id")
    data["members"] = [team_member_dict(m, org_roles) for m in members]
    projects = visible_projects(membership).filter(teams=team).order_by("name", "id")
    data["projects"] = [project_ref(p) for p in projects]
    return data


def _get_team(membership: Membership, team_slug: str) -> Team:
    team = membership.organization.teams.filter(slug=team_slug).first()
    if team is None:
        raise exceptions.NotFound("Equipo no encontrado.")
    return team


def _can_manage_team_members(membership: Membership, team: Team) -> bool:
    if role_at_least(membership.role, Role.ADMIN):
        return True
    return TeamMembership.objects.filter(team=team, user=membership.user, role=TeamRole.ADMIN).exists()


# --- input serializers ------------------------------------------------------------------------


class TeamNameSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100, trim_whitespace=True)


class TeamMemberSerializer(serializers.Serializer):
    userId = serializers.IntegerField()  # noqa: N815 (API field name)
    role = serializers.ChoiceField(choices=TeamRole.values, default=TeamRole.MEMBER)


class TeamRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=TeamRole.values)


class TeamProjectSerializer(serializers.Serializer):
    project = serializers.CharField(max_length=50)


class SecuritySerializer(serializers.Serializer):
    openMembership = serializers.BooleanField()  # noqa: N815 (API field name)


class SsoSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(default=False)
    idpMetadataUrl = serializers.URLField(max_length=500, required=False, allow_blank=True, default="")  # noqa: N815
    idpMetadataXml = serializers.CharField(  # noqa: N815
        max_length=1_000_000, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    idpEntityId = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")  # noqa: N815
    idpSsoUrl = serializers.URLField(max_length=500, required=False, allow_blank=True, default="")  # noqa: N815
    idpCertificate = serializers.CharField(  # noqa: N815
        max_length=50_000, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    attributeEmail = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")  # noqa: N815
    attributeName = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")  # noqa: N815
    defaultRole = serializers.ChoiceField(choices=[Role.VIEWER, Role.MEMBER, Role.ADMIN], default=Role.MEMBER)  # noqa: N815
    requireSso = serializers.BooleanField(default=False)  # noqa: N815


# --- teams ------------------------------------------------------------------------------------


class TeamListView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        my_roles = _my_team_roles(membership)
        teams = _annotated_teams(membership.organization)
        return Response([team_summary(t, my_roles.get(t.pk)) for t in teams])

    def post(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = TeamNameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"]
        organization = membership.organization
        if organization.teams.filter(name__iexact=name).exists():
            raise Conflict("Ya existe un equipo con ese nombre.")
        team = Team.objects.create(organization=organization, name=name)
        audit.log(request, organization, "team.create", target=team)
        return Response(team_detail(team, membership), status=status.HTTP_201_CREATED)


class TeamDetailView(APIView):
    def get(self, request, org, team):
        membership = get_membership(request, org)
        return Response(team_detail(_get_team(membership, team), membership))

    def patch(self, request, org, team):
        membership = get_membership(request, org, Role.ADMIN)
        team_obj = _get_team(membership, team)
        serializer = TeamNameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"]
        if name != team_obj.name:
            if membership.organization.teams.filter(name__iexact=name).exclude(pk=team_obj.pk).exists():
                raise Conflict("Ya existe un equipo con ese nombre.")
            old = team_obj.name
            team_obj.name = name
            team_obj.save(update_fields=["name"])
            audit.log(request, membership.organization, "team.rename", target=team_obj, data={"from": old, "to": name})
        return Response(team_detail(team_obj, membership))

    def delete(self, request, org, team):
        membership = get_membership(request, org, Role.ADMIN)
        team_obj = _get_team(membership, team)
        audit.log(request, membership.organization, "team.delete", target=team_obj)
        team_obj.delete()
        return no_content()


class TeamMembersView(APIView):
    def post(self, request, org, team):
        membership = get_membership(request, org)
        team_obj = _get_team(membership, team)
        if not _can_manage_team_members(membership, team_obj):
            raise exceptions.PermissionDenied("Solo administradores de la organización o del equipo pueden hacerlo.")
        serializer = TeamMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user_id = serializer.validated_data["userId"]
        role = serializer.validated_data["role"]
        target = membership.organization.memberships.select_related("user").filter(user_id=user_id).first()
        if target is None:
            raise bad_request("Esa persona no es miembro de la organización.")
        with transaction.atomic():
            if TeamMembership.objects.filter(team=team_obj, user_id=user_id).exists():
                raise Conflict("Esa persona ya está en el equipo.")
            TeamMembership.objects.create(team=team_obj, user_id=user_id, role=role)
        audit.log(
            request,
            membership.organization,
            "team.member_add",
            target=team_obj,
            data={"userId": user_id, "email": target.user.email, "role": role},
        )
        return Response(team_detail(team_obj, membership), status=status.HTTP_201_CREATED)


class TeamMemberDetailView(APIView):
    def _target(self, team_obj, user_id) -> TeamMembership:
        target = team_obj.memberships.select_related("user").filter(user_id=user_id).first()
        if target is None:
            raise exceptions.NotFound("Esa persona no está en el equipo.")
        return target

    def patch(self, request, org, team, user_id):
        membership = get_membership(request, org)
        team_obj = _get_team(membership, team)
        if not _can_manage_team_members(membership, team_obj):
            raise exceptions.PermissionDenied("Solo administradores de la organización o del equipo pueden hacerlo.")
        serializer = TeamRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        target = self._target(team_obj, user_id)
        new_role = serializer.validated_data["role"]
        if target.role != new_role:
            old = target.role
            target.role = new_role
            target.save(update_fields=["role"])
            audit.log(
                request,
                membership.organization,
                "team.member_role",
                target=team_obj,
                data={"userId": target.user_id, "email": target.user.email, "from": old, "to": new_role},
            )
        return Response(team_detail(team_obj, membership))

    def delete(self, request, org, team, user_id):
        membership = get_membership(request, org)
        team_obj = _get_team(membership, team)
        is_self = membership.user_id == int(user_id)
        if not is_self and not _can_manage_team_members(membership, team_obj):
            raise exceptions.PermissionDenied("Solo administradores de la organización o del equipo pueden hacerlo.")
        target = self._target(team_obj, user_id)
        audit.log(
            request,
            membership.organization,
            "team.member_remove",
            target=team_obj,
            data={"userId": target.user_id, "email": target.user.email, "self": is_self},
        )
        target.delete()
        return no_content()


class TeamProjectsView(APIView):
    def post(self, request, org, team):
        membership = get_membership(request, org, Role.ADMIN)
        team_obj = _get_team(membership, team)
        serializer = TeamProjectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = membership.organization.projects.filter(slug=serializer.validated_data["project"]).first()
        if project is None:
            raise exceptions.NotFound("Proyecto no encontrado.")
        if team_obj.projects.filter(pk=project.pk).exists():
            raise Conflict("El equipo ya tiene acceso a ese proyecto.")
        team_obj.projects.add(project)
        audit.log(
            request,
            membership.organization,
            "team.project_add",
            target=team_obj,
            data={"project": project.slug, "projectId": project.pk},
        )
        return Response(team_detail(team_obj, membership), status=status.HTTP_201_CREATED)


class TeamProjectDetailView(APIView):
    def delete(self, request, org, team, project):
        membership = get_membership(request, org, Role.ADMIN)
        team_obj = _get_team(membership, team)
        project_obj = team_obj.projects.filter(slug=project).first()
        if project_obj is None:
            raise exceptions.NotFound("El equipo no tiene acceso a ese proyecto.")
        team_obj.projects.remove(project_obj)
        audit.log(
            request,
            membership.organization,
            "team.project_remove",
            target=team_obj,
            data={"project": project_obj.slug, "projectId": project_obj.pk},
        )
        return no_content()


class ProjectTeamsView(APIView):
    """Teams with access to a project (`GET .../projects/{project}/teams`)."""

    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        my_roles = _my_team_roles(membership)
        teams = _annotated_teams(membership.organization).filter(projects=project_obj)
        return Response(
            {
                "openMembership": membership.organization.open_membership,
                "teams": [team_summary(t, my_roles.get(t.pk)) for t in teams],
            }
        )


# --- security settings ------------------------------------------------------------------------


def _scim_base_url(org_slug: str) -> str:
    return f"{settings.WARDEN_PUBLIC_URL}/scim/v2/{org_slug}"


def sso_dict(config: SamlConfig | None) -> dict | None:
    if config is None:
        return None
    return {
        "enabled": config.enabled,
        "configured": config.is_configured,
        "idpMetadataUrl": config.idp_metadata_url,
        "idpEntityId": config.idp_entity_id,
        "idpSsoUrl": config.idp_sso_url,
        "idpCertificate": config.idp_x509_cert,
        "certificates": certificate_info(config.idp_x509_cert),
        "attributeEmail": config.attribute_email,
        "attributeName": config.attribute_name,
        "defaultRole": config.default_role,
        "requireSso": config.require_sso,
        "updatedAt": iso(config.updated_at),
    }


def scim_dict(config: ScimConfig | None, org_slug: str) -> dict:
    return {
        "enabled": bool(config and config.enabled),
        "tokenHint": (config.token_hint if config and config.enabled else None),
        "tokenCreatedAt": iso(config.token_created_at) if config and config.enabled else None,
        "lastUsedAt": iso(config.last_used_at) if config and config.enabled else None,
        "baseUrl": _scim_base_url(org_slug),
    }


def security_dict(membership: Membership) -> dict:
    organization = membership.organization
    return {
        "openMembership": organization.open_membership,
        "canManageIdentity": membership.role == Role.OWNER,
        "sp": sp_urls(organization.slug),
        "sso": sso_dict(SamlConfig.objects.filter(organization=organization).first()),
        "scim": scim_dict(ScimConfig.objects.filter(organization=organization).first(), organization.slug),
    }


class SecurityView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        return Response(security_dict(membership))

    def patch(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = SecuritySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = membership.organization
        value = serializer.validated_data["openMembership"]
        if organization.open_membership != value:
            organization.open_membership = value
            organization.save(update_fields=["open_membership"])
            audit.log(request, organization, "org.open_membership", target=organization, data={"openMembership": value})
        return Response(security_dict(membership))


class SsoView(APIView):
    def put(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        serializer = SsoSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        organization = membership.organization
        config = SamlConfig.objects.filter(organization=organization).first() or SamlConfig(organization=organization)

        entity_id = data["idpEntityId"].strip()
        sso_url = data["idpSsoUrl"].strip()
        certificate = data["idpCertificate"]
        metadata_xml = data["idpMetadataXml"]
        metadata_url = data["idpMetadataUrl"].strip()
        try:
            if not metadata_xml and metadata_url:
                metadata_xml = fetch_idp_metadata(metadata_url)
            if metadata_xml:
                parsed = parse_idp_metadata(metadata_xml)
                entity_id = entity_id or parsed["entity_id"]
                sso_url = sso_url or parsed["sso_url"]
                certificate = certificate or parsed["certificates"]
            certificate = normalize_certificates(certificate)
        except SamlConfigError as exc:
            raise bad_request(str(exc)) from None
        if sso_url and not sso_url.lower().startswith("https://") and not settings.DEBUG:
            raise bad_request("La URL de SSO del IdP debe usar https://.")

        config.enabled = data["enabled"]
        config.idp_metadata_url = metadata_url
        config.idp_metadata_xml = metadata_xml
        config.idp_entity_id = entity_id
        config.idp_sso_url = sso_url
        config.idp_x509_cert = certificate
        config.attribute_email = data["attributeEmail"].strip()
        config.attribute_name = data["attributeName"].strip()
        config.default_role = data["defaultRole"]
        config.require_sso = data["requireSso"]
        if config.enabled and not config.is_configured:
            raise bad_request("Para activar SSO hacen falta el entity ID, la URL de SSO y el certificado del IdP.")
        config.save()
        audit.log(
            request,
            organization,
            "sso.update",
            target=("sso", organization.pk, "Configuración SAML"),
            data={
                "enabled": config.enabled,
                "requireSso": config.require_sso,
                "defaultRole": config.default_role,
                "idpEntityId": config.idp_entity_id,
                "idpSsoUrl": config.idp_sso_url,
                "metadataUrl": config.idp_metadata_url,
                "certificates": [c["fingerprintSha256"] for c in certificate_info(config.idp_x509_cert)],
            },
        )
        return Response(security_dict(membership))

    def delete(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        deleted, _ = SamlConfig.objects.filter(organization=membership.organization).delete()
        if deleted:
            audit.log(
                request,
                membership.organization,
                "sso.delete",
                target=("sso", membership.organization_id, "Configuración SAML"),
            )
        return no_content()


def generate_scim_token() -> str:
    return "wscim_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ScimTokenView(APIView):
    def post(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        organization = membership.organization
        token = generate_scim_token()
        config, _ = ScimConfig.objects.get_or_create(organization=organization)
        rotated = config.enabled
        config.token_hash = hash_token(token)
        config.token_hint = f"wscim_…{token[-4:]}"
        config.token_created_at = timezone.now()
        config.last_used_at = None
        config.save()
        audit.log(
            request,
            organization,
            "scim.token_rotate",
            target=("scim", organization.pk, "Token SCIM"),
            data={"rotated": rotated, "hint": config.token_hint},
        )
        data = scim_dict(config, organization.slug)
        data["token"] = token  # shown once; only the hash is stored
        return Response(data, status=status.HTTP_201_CREATED)

    def delete(self, request, org):
        membership = get_membership(request, org, Role.OWNER)
        config = ScimConfig.objects.filter(organization=membership.organization).first()
        if config is not None and config.enabled:
            config.token_hash = ""
            config.token_hint = ""
            config.token_created_at = None
            config.save()
            audit.log(
                request,
                membership.organization,
                "scim.token_revoke",
                target=("scim", membership.organization_id, "Token SCIM"),
            )
        return no_content()


# --- audit log --------------------------------------------------------------------------------


def audit_entry_dict(entry: AuditLogEntry) -> dict:
    actor = entry.actor
    return {
        "id": entry.pk,
        "action": entry.action,
        "actionLabel": audit.ACTIONS.get(entry.action, entry.action),
        "actor": (
            {"id": actor.pk, "email": actor.email, "name": actor.display_name, "picture": actor.picture or None}
            if actor
            else None
        ),
        "actorLabel": entry.actor_label or None,
        # "admin" / "supervisor" when the actor is Pattern (platform role at that moment).
        "actorPlatform": entry.actor_platform or None,
        "targetType": entry.target_type or None,
        "targetId": entry.target_id or None,
        "targetLabel": entry.target_label or None,
        "data": entry.data or {},
        "ip": entry.ip,
        "userAgent": entry.user_agent or None,
        "createdAt": iso(entry.created_at),
    }


class AuditLogView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        entries = AuditLogEntry.objects.filter(organization=membership.organization).select_related("actor")
        action = (request.query_params.get("action") or "").strip()
        if action:
            entries = (
                entries.filter(action=action) if "." in action else entries.filter(action__startswith=f"{action}.")
            )
        actor = (request.query_params.get("actor") or "").strip()
        if actor:
            if actor.isdigit():
                entries = entries.filter(actor_id=int(actor))
            elif actor == "none":
                entries = entries.filter(actor__isnull=True, actor_label="")
            else:
                entries = entries.filter(Q(actor_label__icontains=actor) | Q(actor__name__icontains=actor))
        total = entries.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50, max_limit=200)
        results = [audit_entry_dict(e) for e in entries.order_by("-created_at", "-id")[offset : offset + limit]]
        return Response(
            {
                "results": results,
                "total": total,
                "page": page,
                "pages": pages,
                "actions": [{"action": k, "label": v} for k, v in audit.ACTIONS.items()],
            }
        )
