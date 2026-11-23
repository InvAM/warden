"""Web API (session auth): debug files of a project and the symbolication details of an event."""

from django.db.models import Q
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import APIView

from issues.models import Event
from issues.views import stacktrace_dict
from orgs.models import Role
from warden.api import get_project, iso, no_content, paginate

from .models import DebugFile


def debug_file_dict(debug_file: DebugFile) -> dict:
    return {
        "id": debug_file.pk,
        "debugId": debug_file.debug_id,
        "codeId": debug_file.code_id or None,
        "objectName": debug_file.object_name,
        "cpuName": debug_file.cpu_name or None,
        "kind": debug_file.kind,
        "features": list(debug_file.features or []),
        "size": debug_file.file.size,
        "sha1": debug_file.file.checksum,
        "dateCreated": iso(debug_file.created_at),
        "releases": list((debug_file.data or {}).get("releases") or []),
    }


class DebugFileListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        qs = DebugFile.objects.filter(project=project_obj)
        query = (request.query_params.get("query") or "").strip()
        if query:
            qs = qs.filter(
                Q(debug_id__icontains=query.lower()) | Q(object_name__icontains=query) | Q(code_id__icontains=query)
            )
        kind = request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        total = qs.count()
        page, limit, offset, pages = paginate(request, total)
        rows = qs.select_related("file").order_by("-created_at", "-id")[offset : offset + limit]
        return Response({"results": [debug_file_dict(d) for d in rows], "total": total, "page": page, "pages": pages})


class DebugFileDetailView(APIView):
    def delete(self, request, org, project, file_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        deleted, _ = DebugFile.objects.filter(project=project_obj, pk=file_id).delete()
        if not deleted:
            raise exceptions.NotFound("Archivo de depuración no encontrado.")
        return no_content()


def _frame_info(frame: dict) -> dict | None:
    data = frame.get("data") or {}
    if "symbolicated" not in data:
        return None
    return {
        "symbolicated": bool(data.get("symbolicated")),
        "sourcemap": data.get("sourcemap"),
        "resolvedWith": data.get("resolved_with") or data.get("symbolicated_with") or data.get("deobfuscated_with"),
        "image": data.get("image"),
    }


class EventSymbolicationView(APIView):
    """Original (minified / obfuscated / unsymbolicated) frames and processing errors of one event."""

    def get(self, request, org, project, event_id):
        _, project_obj = get_project(request, org, project)
        event = Event.objects.filter(project=project_obj, event_id=event_id.replace("-", "").lower()).first()
        if event is None:
            raise exceptions.NotFound("Evento no encontrado.")
        data = event.data or {}
        exceptions_out = []
        for exc in (data.get("exception") or {}).get("values") or []:
            frames = ((exc.get("stacktrace") or {}).get("frames")) or []
            exceptions_out.append(
                {
                    "type": exc.get("type"),
                    "value": exc.get("value"),
                    "module": exc.get("module"),
                    "mechanism": exc.get("mechanism"),
                    "rawStacktrace": stacktrace_dict(exc.get("raw_stacktrace")),
                    "frames": [_frame_info(f) for f in frames],
                }
            )
        images = [
            {
                "type": i.get("type"),
                "debugId": i.get("debug_id") or i.get("uuid"),
                "codeFile": i.get("code_file"),
                "imageAddr": i.get("image_addr"),
            }
            for i in ((data.get("debug_meta") or {}).get("images") or [])[:200]
        ]
        return Response(
            {
                "eventId": event.event_id,
                "hasRawStacktrace": any(e["rawStacktrace"] for e in exceptions_out),
                "exceptions": exceptions_out,
                "images": images,
                "errors": data.get("processing_errors") or [],
            }
        )
