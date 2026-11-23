"""Access policy of an organization and the platform audit log.

- `GET/PUT /api/orgs/{org}/access-policy`: email domains that join the organization on login and their role
  (owners and admins), plus what only a Pattern admin changes: the "administrada por Pattern" note and the
  retention minimum.
- `GET /api/platform/audit-log`: platform-level entries (organizations created and deleted, platform roles),
  for Pattern admins and supervisors.
"""

import re

from django.db import transaction
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.services import PUBLIC_EMAIL_DOMAINS
from orgs.models import DOMAIN_JOIN_ROLES, Role, role_at_least
from warden.api import bad_request, get_membership, paginate

from . import audit
from .models import AuditLogEntry
from .platform import is_platform_admin, platform_role
from .views import audit_entry_dict

MAX_DOMAINS = 20
DOMAIN_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
MAX_MIN_RETENTION_DAYS = 3650


def policy_dict(membership) -> dict:
    organization = membership.organization
    return {
        "allowedDomains": list(organization.allowed_domains or []),
        "domainDefaultRole": organization.domain_default_role,
        "managedByPattern": organization.managed_by_pattern,
        "minRetentionDays": organization.min_retention_days,
        "canEditDomains": role_at_least(membership.role, Role.ADMIN) and membership.role != Role.VIEWER,
        "canEditPlatform": is_platform_admin(membership.user),
    }


def clean_domains(value) -> list[str]:
    if not isinstance(value, list):
        raise bad_request("`allowedDomains` debe ser una lista de dominios.")
    if len(value) > MAX_DOMAINS:
        raise bad_request(f"Puedes indicar hasta {MAX_DOMAINS} dominios.")
    out = []
    for raw in value:
        domain = str(raw).strip().lower().lstrip("@")
        if not DOMAIN_RE.match(domain):
            raise bad_request(f"«{raw}» no es un dominio válido (p. ej. pepitostore.com).")
        if domain in PUBLIC_EMAIL_DOMAINS:
            raise bad_request(f"«{domain}» es un correo público: cualquiera podría entrar. Invita a esas personas.")
        if domain not in out:
            out.append(domain)
    return out


class PolicySerializer(serializers.Serializer):
    allowedDomains = serializers.ListField(child=serializers.CharField(max_length=253), required=False)  # noqa: N815
    domainDefaultRole = serializers.ChoiceField(choices=[r for r, _ in DOMAIN_JOIN_ROLES], required=False)  # noqa: N815
    managedByPattern = serializers.BooleanField(required=False)  # noqa: N815
    minRetentionDays = serializers.IntegerField(  # noqa: N815
        min_value=1, max_value=MAX_MIN_RETENTION_DAYS, allow_null=True, required=False
    )


class AccessPolicyView(APIView):
    def get(self, request, org):
        membership = get_membership(request, org)
        return Response(policy_dict(membership))

    def put(self, request, org):
        membership = get_membership(request, org, Role.ADMIN)
        serializer = PolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        platform_fields = {"managedByPattern", "minRetentionDays"} & set(data)
        if platform_fields and not is_platform_admin(request.user):
            raise exceptions.PermissionDenied("Solo Pattern (administrador de la plataforma) cambia esa configuración.")
        organization = membership.organization
        with transaction.atomic():
            if "allowedDomains" in data or "domainDefaultRole" in data:
                domains = clean_domains(data["allowedDomains"]) if "allowedDomains" in data else None
                changed = {}
                if domains is not None and domains != list(organization.allowed_domains or []):
                    organization.allowed_domains = domains
                    changed["allowedDomains"] = domains
                role = data.get("domainDefaultRole")
                if role is not None and role != organization.domain_default_role:
                    organization.domain_default_role = role
                    changed["domainDefaultRole"] = role
                if changed:
                    organization.save(update_fields=["allowed_domains", "domain_default_role"])
                    audit.log(request, organization, "org.domains", target=organization, data=changed)
            if "managedByPattern" in data and data["managedByPattern"] != organization.managed_by_pattern:
                organization.managed_by_pattern = data["managedByPattern"]
                organization.save(update_fields=["managed_by_pattern"])
                value = {"managedByPattern": organization.managed_by_pattern}
                audit.log(request, organization, "org.managed_by_pattern", target=organization, data=value)
            if "minRetentionDays" in data and data["minRetentionDays"] != organization.min_retention_days:
                old = organization.min_retention_days
                organization.min_retention_days = data["minRetentionDays"]
                organization.save(update_fields=["min_retention_days"])
                value = {"from": old, "to": organization.min_retention_days}
                audit.log(request, organization, "org.min_retention", target=organization, data=value)
        return Response(policy_dict(membership))


class PlatformAuditLogView(APIView):
    def get(self, request):
        if platform_role(request.user) is None:
            raise exceptions.NotFound("No encontrado.")
        entries = AuditLogEntry.objects.filter(organization__isnull=True).select_related("actor")
        total = entries.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50, max_limit=200)
        results = [audit_entry_dict(e) for e in entries.order_by("-created_at", "-id")[offset : offset + limit]]
        return Response({"results": results, "total": total, "page": page, "pages": pages})
