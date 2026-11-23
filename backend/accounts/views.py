import logging

from django.conf import settings
from django.contrib.auth import login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from google.auth.exceptions import GoogleAuthError, TransportError
from rest_framework import exceptions, serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from warden.api import no_content, user_organizations

from .services import may_sign_in, serialize_user, upsert_user

logger = logging.getLogger("warden.auth")


def verify_google_credential(credential: str) -> dict:
    """Verify a Google Identity Services ID token. Isolated so tests can mock it."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(credential, google_requests.Request(), settings.GOOGLE_CLIENT_ID)


class GoogleUnavailable(exceptions.APIException):
    status_code = 503
    default_detail = "No se pudo verificar la credencial con Google. Inténtalo de nuevo."


def _domain_error() -> exceptions.PermissionDenied:
    domains = ", ".join(settings.ALLOWED_EMAIL_DOMAINS)
    return exceptions.PermissionDenied(
        "Tu correo todavía no tiene acceso a Warden. Pide a tu organización que te invite"
        + (f" o usa un correo de: {domains}." if domains else ".")
    )


@method_decorator(ensure_csrf_cookie, name="dispatch")
class AuthConfigView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(
            {
                "googleClientId": settings.GOOGLE_CLIENT_ID,
                "allowedDomains": settings.ALLOWED_EMAIL_DOMAINS,
                "devLogin": settings.WARDEN_DEV_LOGIN,
                "magicLink": settings.WARDEN_MAGIC_LINK,
                "openOrgCreation": settings.WARDEN_OPEN_ORG_CREATION,
            }
        )


class GoogleCredentialSerializer(serializers.Serializer):
    credential = serializers.CharField(max_length=8192)


class GoogleLoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.GOOGLE_CLIENT_ID:
            raise exceptions.NotFound("El inicio de sesión con Google no está configurado.")
        serializer = GoogleCredentialSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            claims = verify_google_credential(serializer.validated_data["credential"])
        except TransportError:
            logger.warning("could not reach Google to verify an ID token")
            raise GoogleUnavailable() from None
        except (ValueError, GoogleAuthError) as exc:
            logger.info("rejected Google credential: %s", type(exc).__name__)
            raise exceptions.AuthenticationFailed("Credencial de Google inválida o expirada.") from None
        email = (claims.get("email") or "").strip().lower()
        if not email or not claims.get("email_verified"):
            raise exceptions.PermissionDenied("El correo de Google no está verificado.")
        if not may_sign_in(email):
            raise _domain_error()
        user = upsert_user(email, name=claims.get("name") or "", picture=claims.get("picture") or "")
        if not user.is_active:
            raise exceptions.PermissionDenied("La cuenta está desactivada.")
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        logger.info("user %s logged in with Google", user.pk)
        return Response({"user": serialize_user(user)})


class DevLoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField(max_length=150, required=False, allow_blank=True)


class DevLoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        if not (settings.DEBUG and settings.WARDEN_DEV_LOGIN):
            raise exceptions.NotFound("No encontrado.")
        serializer = DevLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].lower()
        if not may_sign_in(email):
            raise _domain_error()
        user = upsert_user(email, name=serializer.validated_data.get("name") or "")
        if not user.is_active:
            raise exceptions.PermissionDenied("La cuenta está desactivada.")
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        return Response({"user": serialize_user(user)})


class LogoutView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        logout(request)
        return no_content()


class MeView(APIView):
    def get(self, request):
        organizations = [
            {"slug": org.slug, "name": org.name, "role": role, "platform": platform}
            for org, role, platform in user_organizations(request)
        ]
        return Response({"user": serialize_user(request.user), "organizations": organizations})
