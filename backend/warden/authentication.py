"""DRF authentication class. Kept apart from `warden.api` because DRF imports it while
`rest_framework.views` is still initializing (importing views here would be circular)."""

from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication, CSRFCheck

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class SessionAuthentication(BaseAuthentication):
    """Django session auth that enforces CSRF on every unsafe request (also anonymous ones, so the
    login endpoints are protected against login CSRF) and answers 401 instead of 403."""

    def authenticate(self, request):
        if request.method not in SAFE_METHODS:
            self.enforce_csrf(request)
        user = getattr(request._request, "user", None)
        if not user or not user.is_active:
            return None
        return (user, None)

    def authenticate_header(self, request):
        return 'Session realm="warden"'

    def enforce_csrf(self, request):
        def dummy_get_response(request):  # pragma: no cover
            return None

        check = CSRFCheck(dummy_get_response)
        check.process_request(request)
        reason = check.process_view(request, None, (), {})
        if reason:
            raise exceptions.PermissionDenied("Token CSRF inválido o ausente.")
