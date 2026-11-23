"""Every change made by a Pattern platform user is audited in the organization it touched.

Most endpoints write their own audit entry (marked with the actor's platform role by `audit.log`). For the
rest, this middleware writes a generic `platform.action` entry (method, path, status) after a successful
unsafe request that went through `warden.api.get_membership`.
"""

from . import audit
from .platform import platform_role

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class PlatformAuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.method in SAFE_METHODS or response.status_code >= 400:
            return response
        organization = getattr(request, "_warden_organization", None)
        if organization is None or getattr(request, "_warden_audited", False):
            return response
        user = getattr(request, "user", None)
        if platform_role(user) is None:
            return response
        data = {"method": request.method, "path": request.path[:200], "status": response.status_code}
        audit.log(request, organization, "platform.action", data=data, actor=user)
        return response
