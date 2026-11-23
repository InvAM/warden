"""Sign-in links sent by email (no password).

1. `POST /api/auth/magic-link {"email"}` always answers the same ("si el correo tiene acceso, te llegó un enlace"),
   so it never tells who has an account. When the email may sign in (`accounts.services.may_sign_in`), a
   single-use token (stored as a SHA-256 hash) is mailed, valid `WARDEN_MAGIC_LINK_TTL_MINUTES`. Requests are
   rate-limited per email and per IP (rows of `MagicLink`, also for emails without access).
2. The link opens `/login/enlace?token=...` in the SPA, which POSTs the token (a GET never signs in: mail scanners
   open links) to `POST /api/auth/magic-link/verify {"token"}`: the token is consumed and the session opened.

Enabled with `WARDEN_MAGIC_LINK`. The email goes out after the response (a thread), so answering does not take
longer for emails with access. In DEBUG without EMAIL_HOST the console mailer prints the link.
"""

import hashlib
import logging
import secrets
import threading
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import login
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.services import may_sign_in, serialize_user, upsert_user
from ingest.views import client_ip

from .audit import _valid_ip
from .models import MagicLink

logger = logging.getLogger("warden.auth")

GENERIC_ANSWER = "Si el correo tiene acceso a Warden, te llegó un enlace para entrar. Revisa tu bandeja."
INVALID_LINK = "El enlace no es válido o ya venció. Pide uno nuevo."


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _rate_limited(email: str, ip: str | None) -> bool:
    since = timezone.now() - timedelta(hours=1)
    recent = MagicLink.objects.filter(created_at__gte=since)
    if recent.filter(email=email).count() >= settings.WARDEN_MAGIC_LINK_PER_EMAIL_HOUR:
        return True
    return bool(ip) and recent.filter(ip=ip).count() >= settings.WARDEN_MAGIC_LINK_PER_IP_HOUR


def _link_url(token: str) -> str:
    return f"{settings.WARDEN_PUBLIC_URL.rstrip('/')}/login/enlace?token={token}"


def _send(email: str, token: str) -> None:
    minutes = settings.WARDEN_MAGIC_LINK_TTL_MINUTES
    body = (
        "Hola,\n\n"
        f"Usa este enlace para entrar a Warden. Vence en {minutes} minutos y sirve una sola vez:\n\n"
        f"{_link_url(token)}\n\n"
        "Si no lo pediste, ignora este correo: nadie entra sin abrir el enlace.\n"
    )
    try:
        EmailMessage("Tu enlace para entrar a Warden", body, settings.DEFAULT_FROM_EMAIL, [email]).send()
    except Exception:  # noqa: BLE001 - never surface delivery problems (would reveal the account)
        logger.exception("could not send a sign-in link")


def _dispatch(email: str, token: str) -> None:
    if getattr(settings, "WARDEN_MAGIC_LINK_SYNC", False):
        _send(email, token)
        return
    threading.Thread(target=_send, args=(email, token), daemon=True).start()


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=128)


class MagicLinkRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        if not settings.WARDEN_MAGIC_LINK:
            raise exceptions.NotFound("El acceso con enlace al correo no está activado.")
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].strip().lower()
        ip = _valid_ip(client_ip(request))
        if _rate_limited(email, ip):
            raise exceptions.Throttled(detail="Pediste demasiados enlaces. Espera un momento e inténtalo de nuevo.")
        now = timezone.now()
        expires = now + timedelta(minutes=settings.WARDEN_MAGIC_LINK_TTL_MINUTES)
        token = None
        if may_sign_in(email):
            token = secrets.token_urlsafe(32)
        MagicLink.objects.create(
            email=email, token_hash=hash_token(token) if token else None, ip=ip, created_at=now, expires_at=expires
        )
        if token:
            transaction.on_commit(lambda: _dispatch(email, token))
        return Response({"detail": GENERIC_ANSWER})


class MagicLinkVerifyView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.WARDEN_MAGIC_LINK:
            raise exceptions.NotFound("El acceso con enlace al correo no está activado.")
        serializer = TokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        now = timezone.now()
        with transaction.atomic():
            link = (
                MagicLink.objects.select_for_update()
                .filter(token_hash=hash_token(serializer.validated_data["token"]))
                .first()
            )
            if link is None or link.used_at is not None or link.expires_at <= now:
                raise exceptions.AuthenticationFailed(INVALID_LINK)
            link.used_at = now
            link.save(update_fields=["used_at"])
            # Access may have been removed since the link was sent.
            if not may_sign_in(link.email):
                raise exceptions.AuthenticationFailed(INVALID_LINK)
            existing = User.objects.filter(email=link.email).first()
            user = upsert_user(link.email, name=existing.name if existing else "")
        if not user.is_active:
            raise exceptions.PermissionDenied("La cuenta está desactivada.")
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        logger.info("user %s logged in with a sign-in link", user.pk)
        return Response({"user": serialize_user(user)})


def purge_expired_links() -> int:
    """Periodic job: rows older than a day are no longer needed (neither to sign in nor to rate-limit)."""
    deleted, _ = MagicLink.objects.filter(created_at__lt=timezone.now() - timedelta(days=1)).delete()
    return deleted
