"""`Authorization: Bearer <token>` authentication for the Sentry-compatible `/api/0/` namespace."""

from dataclasses import dataclass, field
from datetime import timedelta

from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from .models import OrgAuthToken, UserApiToken
from .tokens import hash_token

# `last_used_at` is refreshed at most this often (avoids one write per API call).
LAST_USED_RESOLUTION = timedelta(minutes=1)


@dataclass
class TokenAuth:
    """`request.auth` for token-authenticated requests."""

    kind: str  # "user" | "org"
    scopes: list[str]
    token_id: int
    organization_id: int | None = None
    organization_slug: str | None = None


@dataclass
class OrgTokenPrincipal:
    """Stands in for `request.user` when an organization auth token is used (there is no user)."""

    organization_id: int
    organization_slug: str
    pk: None = None
    id: None = None
    email: str = ""
    name: str = ""
    is_active: bool = True
    is_authenticated: bool = True
    is_anonymous: bool = False
    is_staff: bool = False
    is_superuser: bool = False
    groups: list = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return f"Token de {self.organization_slug}"


def _touch(model, token) -> None:
    now = timezone.now()
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_RESOLUTION:
        model.objects.filter(pk=token.pk).update(last_used_at=now)
        token.last_used_at = now


def authenticate_token(raw: str):
    """Return `(user_or_principal, TokenAuth)` or raise AuthenticationFailed."""
    digest = hash_token(raw)
    user_token = UserApiToken.objects.select_related("user").filter(token_hash=digest).first()
    if user_token is not None:
        if user_token.expires_at and user_token.expires_at <= timezone.now():
            raise exceptions.AuthenticationFailed("El token expiró.")
        if not user_token.user.is_active:
            raise exceptions.AuthenticationFailed("Usuario inactivo.")
        _touch(UserApiToken, user_token)
        return user_token.user, TokenAuth("user", list(user_token.scopes or []), user_token.pk)
    org_token = OrgAuthToken.objects.select_related("organization").filter(token_hash=digest).first()
    if org_token is not None:
        _touch(OrgAuthToken, org_token)
        org = org_token.organization
        principal = OrgTokenPrincipal(organization_id=org.pk, organization_slug=org.slug)
        return principal, TokenAuth("org", list(org_token.scopes or []), org_token.pk, org.pk, org.slug)
    raise exceptions.AuthenticationFailed("Token inválido.")


class BearerTokenAuthentication(BaseAuthentication):
    keywords = (b"bearer", b"token")

    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if not header or header[0].lower() not in self.keywords:
            return None
        if len(header) != 2:
            raise exceptions.AuthenticationFailed("Cabecera Authorization inválida.")
        try:
            raw = header[1].decode("ascii")
        except UnicodeDecodeError:
            raise exceptions.AuthenticationFailed("Token inválido.") from None
        return authenticate_token(raw)

    def authenticate_header(self, request):
        return 'Bearer realm="warden"'
