"""API tokens: personal (user) tokens with scopes and organization auth tokens for CI.

Tokens are shown once at creation; only a SHA-256 hash and the last characters are stored.
"""

from django.conf import settings
from django.db import models

# Scopes a personal token may carry (subset of Sentry's).
USER_SCOPES = [
    "org:read",
    "org:write",
    "project:read",
    "project:write",
    "project:releases",
    "event:read",
    "event:write",
    "member:read",
]
DEFAULT_USER_SCOPES = ["org:read", "project:read", "project:releases", "event:read"]
# Organization auth tokens always carry `org:ci` (releases, source maps, debug files), like Sentry's.
ORG_TOKEN_SCOPES = ["org:ci"]


class UserApiToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=100)
    scopes = models.JSONField(default=list)
    token_hash = models.CharField(max_length=64, unique=True)
    token_last_chars = models.CharField(max_length=8)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "token personal"
        verbose_name_plural = "tokens personales"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.user} · {self.name}"


class OrgAuthToken(models.Model):
    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="auth_tokens")
    name = models.CharField(max_length=100)
    scopes = models.JSONField(default=list)
    token_hash = models.CharField(max_length=64, unique=True)
    token_last_chars = models.CharField(max_length=8)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "token de organización"
        verbose_name_plural = "tokens de organización"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.organization} · {self.name}"
