from django.conf import settings
from django.db import models
from django.utils import timezone

from orgs.models import Organization, Role


class AuditLogEntry(models.Model):
    """Who did what in an organization (or, with no organization, on the platform). Written through
    `access.audit.log()`; append-only: nothing in the app edits or deletes entries except the retention job."""

    organization = models.ForeignKey(
        Organization, null=True, blank=True, on_delete=models.CASCADE, related_name="audit_entries"
    )
    # Null for actions done by an identity provider (SCIM) or by a deleted user (see `actor_label`).
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_label = models.CharField(max_length=254, blank=True)
    # Platform role of the actor at that moment ("admin" / "supervisor"): actions done by Pattern.
    actor_platform = models.CharField(max_length=16, blank=True)
    action = models.CharField(max_length=64)
    target_type = models.CharField(max_length=32, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=200, blank=True)
    data = models.JSONField(default=dict, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="audit_org_created"),
            models.Index(fields=["organization", "action"], name="audit_org_action"),
            models.Index(fields=["created_at"], name="audit_created"),
        ]
        verbose_name = "registro de auditoría"
        verbose_name_plural = "registros de auditoría"

    def __str__(self) -> str:
        scope = self.organization.slug if self.organization_id else "plataforma"
        return f"{scope} · {self.action} · {self.actor_label or '-'}"


class SamlConfig(models.Model):
    """SAML 2.0 identity provider of an organization (Warden is the service provider)."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="saml_config")
    enabled = models.BooleanField(default=False)
    idp_metadata_url = models.URLField(max_length=500, blank=True)
    idp_metadata_xml = models.TextField(blank=True)
    idp_entity_id = models.CharField(max_length=500, blank=True)
    idp_sso_url = models.URLField(max_length=500, blank=True)
    # One or more PEM / base64 certificates (several while the IdP rotates its signing key).
    idp_x509_cert = models.TextField(blank=True)
    # Attribute holding the email (empty = the NameID) and the display name (empty = common names).
    attribute_email = models.CharField(max_length=200, blank=True)
    attribute_name = models.CharField(max_length=200, blank=True)
    default_role = models.CharField(
        max_length=10,
        choices=[(Role.VIEWER, "Viewer"), (Role.MEMBER, "Developer"), (Role.ADMIN, "Admin")],
        default=Role.MEMBER,
    )
    # Non-owner members must sign in through the IdP to use the organization.
    require_sso = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "configuración SAML"
        verbose_name_plural = "configuraciones SAML"

    def __str__(self) -> str:
        return f"SAML de {self.organization}"

    @property
    def is_configured(self) -> bool:
        return bool(self.idp_entity_id and self.idp_sso_url and self.idp_x509_cert)


class SamlNonceKind(models.TextChoices):
    REQUEST = "request", "AuthnRequest pendiente"
    ASSERTION = "assertion", "Aserción usada"
    TICKET = "ticket", "Ticket de inicio de sesión"


class SamlNonce(models.Model):
    """One-time values of the SAML flow: pending AuthnRequest ids, used assertion ids (replay
    protection) and login tickets. Expired rows are deleted by the worker."""

    kind = models.CharField(max_length=10, choices=SamlNonceKind.choices)
    value = models.CharField(max_length=255)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "value"], name="uniq_saml_nonce")]
        indexes = [models.Index(fields=["expires_at"], name="saml_nonce_expires")]

    def __str__(self) -> str:
        return f"{self.kind}:{self.value}"


class ScimConfig(models.Model):
    """SCIM 2.0 provisioning of an organization: bearer token stored as a SHA-256 hash."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="scim_config")
    token_hash = models.CharField(max_length=64, blank=True)
    token_hint = models.CharField(max_length=24, blank=True)
    token_created_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "configuración SCIM"
        verbose_name_plural = "configuraciones SCIM"

    def __str__(self) -> str:
        return f"SCIM de {self.organization}"

    @property
    def enabled(self) -> bool:
        return bool(self.token_hash)


class ScimIdentity(models.Model):
    """A user provisioned by an organization's identity provider. Kept while the user is
    deactivated (no membership) so the IdP can still read and reactivate them."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="scim_identities")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="scim_identities")
    external_id = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "user"], name="uniq_scim_identity")]
        verbose_name = "identidad SCIM"
        verbose_name_plural = "identidades SCIM"

    def __str__(self) -> str:
        return f"{self.user} @ {self.organization} (SCIM)"


class PlatformRoleName(models.TextChoices):
    ADMIN = "admin", "Pattern Admin"
    SUPERVISOR = "supervisor", "Pattern Supervisor"
    # Data-blind administration: manages organizations, people and projects (the platform panel), never sees
    # project data. Not an organization role: get_membership gives it no access to any organization.
    MANAGER = "manager", "Gestor de plataforma"


class PlatformRole(models.Model):
    """Access to the whole platform (every organization), held by Pattern. Not an organization membership:
    organization owners can neither see it as editable nor remove it. Granted with
    `manage.py warden_platform_role`."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="platform_role")
    role = models.CharField(max_length=16, choices=PlatformRoleName.choices)
    granted_at = models.DateTimeField(default=timezone.now)
    granted_by = models.CharField(max_length=254, blank=True)

    class Meta:
        verbose_name = "rol de plataforma"
        verbose_name_plural = "roles de plataforma"

    def __str__(self) -> str:
        return f"{self.user} ({self.role})"


class MagicLink(models.Model):
    """One sign-in link request. The token is stored as a SHA-256 hash and works once, until `expires_at`.
    Rows without a token are requests for emails without access (kept only for rate limiting)."""

    email = models.EmailField()
    token_hash = models.CharField(max_length=64, null=True, blank=True, unique=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["email", "created_at"], name="magic_email_created"),
            models.Index(fields=["ip", "created_at"], name="magic_ip_created"),
            models.Index(fields=["expires_at"], name="magic_expires"),
        ]
        verbose_name = "enlace de acceso"
        verbose_name_plural = "enlaces de acceso"

    def __str__(self) -> str:
        return f"{self.email} · {self.created_at:%Y-%m-%d %H:%M}"
