"""Audit log helper.

    from access import audit
    audit.log(request, organization, "project.create", target=project, data={"platform": "django"})

`target` is a model instance (type, id and label are derived from it), a `(type, id, label)` tuple or
None. `request` may be None (background jobs); then there is no actor, IP or user agent unless `actor`
is given. `organization` None logs a platform-level entry. Entries of actors with a platform role are marked
(`actor_platform`): actions done by Pattern. Never put secrets (tokens, keys, certificates) in `data`.
"""

import ipaddress
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from ingest.views import client_ip

from .models import AuditLogEntry
from .platform import platform_role

# Known actions (the UI offers them as filters; other features may log their own).
ACTIONS: dict[str, str] = {
    "org.rename": "Organización renombrada",
    "org.open_membership": "Acceso abierto a proyectos cambiado",
    "member.invite": "Invitación enviada",
    "member.invite_resend": "Invitación reenviada",
    "member.add": "Miembro agregado",
    "member.remove": "Miembro quitado",
    "member.leave": "Miembro salió",
    "member.role": "Rol de miembro cambiado",
    "invitation.cancel": "Invitación cancelada",
    "team.create": "Equipo creado",
    "team.rename": "Equipo renombrado",
    "team.delete": "Equipo eliminado",
    "team.member_add": "Miembro agregado al equipo",
    "team.member_remove": "Miembro quitado del equipo",
    "team.member_role": "Rol en el equipo cambiado",
    "team.project_add": "Proyecto agregado al equipo",
    "team.project_remove": "Proyecto quitado del equipo",
    "project.create": "Proyecto creado",
    "project.rename": "Proyecto renombrado",
    "project.platform": "Plataforma del proyecto cambiada",
    "project.rate_limit": "Límite de eventos cambiado",
    "project.delete": "Proyecto eliminado",
    "key.create": "Clave creada",
    "key.rename": "Clave renombrada",
    "key.enable": "Clave activada",
    "key.disable": "Clave desactivada",
    "key.delete": "Clave eliminada",
    "alerts.update": "Alertas cambiadas",
    "alert_rule.create": "Regla de alerta creada",
    "alert_rule.update": "Regla de alerta cambiada",
    "alert_rule.delete": "Regla de alerta eliminada",
    "metric_alert.create": "Alerta de métrica creada",
    "metric_alert.update": "Alerta de métrica cambiada",
    "metric_alert.delete": "Alerta de métrica eliminada",
    "inbound_filters.update": "Filtros de entrada cambiados",
    "privacy.update": "Privacidad cambiada",
    "privacy.purge": "Purga de datos solicitada",
    "privacy.purge_done": "Purga de datos completada",
    "sso.update": "SSO configurado",
    "sso.delete": "SSO eliminado",
    "sso.login": "Inicio de sesión con SSO",
    "scim.token_rotate": "Token SCIM generado",
    "scim.token_revoke": "Token SCIM revocado",
    "auth_token.create": "Token de organización creado",
    "auth_token.revoke": "Token de organización revocado",
    "api_token.create": "Token personal creado",
    "api_token.revoke": "Token personal revocado",
    "org.create": "Organización creada",
    "org.delete": "Organización eliminada",
    "org.domains": "Dominios de la organización cambiados",
    "org.managed_by_pattern": "Aviso de administración de Pattern cambiado",
    "org.min_retention": "Retención mínima cambiada",
    "org.transfer_ownership": "Propiedad de la organización transferida",
    "member.access": "Acceso de miembro cambiado",
    "member.expired": "Acceso de miembro vencido",
    "member.domain_join": "Miembro unido por dominio",
    "issue.delete": "Issue eliminado",
    "replay.delete": "Grabación eliminada",
    "feedback.delete": "Feedback eliminado",
    "server.delete": "Servidor eliminado",
    "platform.role_grant": "Rol de plataforma otorgado",
    "platform.role_revoke": "Rol de plataforma retirado",
    "platform.supervisor_access": "Pattern revisó la organización",
    "platform.action": "Acción de Pattern",
    "project.transfer_out": "Proyecto transferido a otra organización",
    "project.transfer_in": "Proyecto recibido de otra organización",
    "project.transfer": "Proyecto transferido entre organizaciones",
}

_ANONYMOUS = object()


def describe(target) -> tuple[str, str, str]:
    """(type, id, label) of an audit target."""
    if target is None:
        return "", "", ""
    if isinstance(target, tuple):
        kind, ident, label = (list(target) + ["", "", ""])[:3]
        return str(kind), str(ident), str(label)[:200]
    kind = target._meta.model_name
    label = ""
    for attr in ("email", "name", "label"):
        value = getattr(target, attr, None)
        if isinstance(value, str) and value:
            label = value
            break
    if kind == "membership":
        kind, label, ident = "user", target.user.email, target.user_id
        return kind, str(ident), label
    if kind == "projectkey":
        kind = "key"
    return kind, str(target.pk), (label or str(target))[:200]


def log(request, organization, action: str, target=None, data: dict | None = None, actor=_ANONYMOUS):
    if actor is _ANONYMOUS:
        user = getattr(request, "user", None)
        actor = user if user is not None and user.is_authenticated else None
    target_type, target_id, target_label = describe(target)
    ip = None
    user_agent = ""
    if request is not None:
        ip = client_ip(request)
        user_agent = (request.headers.get("User-Agent") or "")[:300]
        # The platform audit middleware skips requests that already wrote an entry.
        getattr(request, "_request", request)._warden_audited = True
    return AuditLogEntry.objects.create(
        organization=organization,
        actor=actor,
        actor_label=actor.email if actor is not None else "",
        actor_platform=(platform_role(actor) or "") if actor is not None else "",
        action=action[:64],
        target_type=target_type[:32],
        target_id=target_id[:64],
        target_label=target_label,
        data=data or {},
        ip=_valid_ip(ip),
        user_agent=user_agent,
    )


def _valid_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def purge_old_entries() -> int:
    """Periodic job: delete entries older than AUDIT_LOG_RETENTION_DAYS (default 365)."""
    days = getattr(settings, "AUDIT_LOG_RETENTION_DAYS", 365)
    cutoff = timezone.now() - timedelta(days=max(1, int(days)))
    deleted, _ = AuditLogEntry.objects.filter(created_at__lt=cutoff).delete()
    return deleted
