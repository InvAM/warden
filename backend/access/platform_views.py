"""Project transfer between organizations from inside an organization (project settings, Pattern admins only).

- `GET /api/orgs/{org}/projects/{project}/transfer/preview?targetOrg=&slug=`: what a transfer would do.
- `POST /api/orgs/{org}/projects/{project}/transfer {"targetOrg", "confirm", "slug"?}`: move the project.

Organization owners get 403. `confirm` must repeat the project's current slug. The administration panel uses the
same service through `/api/platform/...` (see `access.admin_views`).
"""

from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orgs.models import Organization
from warden.api import Conflict, get_project

from . import transfer as transfer_service
from .platform import platform_role, require_platform_admin

WHAT = "transferir proyectos entre organizaciones"


def _require_platform(request) -> str:
    role = platform_role(request.user)
    if role is None:
        raise exceptions.NotFound("No encontrado.")
    return role


def _target_org(slug: str | None) -> Organization:
    target = Organization.objects.filter(slug=(slug or "").strip()).first()
    if target is None:
        raise exceptions.ValidationError({"detail": ["Elige la organización de destino."]})
    return target


def _raise(error: transfer_service.TransferError):
    if error.code == "slug_taken":
        exc = Conflict(error.message)
    else:
        exc = exceptions.ValidationError({"detail": [error.message]})
    exc.extra = {"code": error.code}
    raise exc


class TransferPreviewView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        require_platform_admin(request, WHAT)
        target = _target_org(request.query_params.get("targetOrg"))
        try:
            data = transfer_service.preview(project_obj, target, request.query_params.get("slug") or None)
        except transfer_service.TransferError as error:
            _raise(error)
        return Response(data)


class TransferSerializer(serializers.Serializer):
    targetOrg = serializers.CharField(max_length=50)  # noqa: N815
    confirm = serializers.CharField(max_length=50)
    slug = serializers.CharField(max_length=50, required=False, allow_blank=True)


class TransferView(APIView):
    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        require_platform_admin(request, WHAT)
        serializer = TransferSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["confirm"].strip() != project_obj.slug:
            raise exceptions.ValidationError(
                {"detail": [f"Para confirmar escribe el identificador del proyecto: {project_obj.slug}"]}
            )
        target = _target_org(data["targetOrg"])
        try:
            result = transfer_service.transfer(project_obj, target, data.get("slug") or None, request=request)
        except transfer_service.TransferError as error:
            _raise(error)
        return Response(result, status=status.HTTP_200_OK)
