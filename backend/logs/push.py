"""Loki push API (`POST /loki/api/v1/push`) and OTLP/HTTP logs (`POST /otlp/v1/logs`).

Plain Django views (no session, no CSRF). Authentication with a project's DSN public key:
- `Authorization: Basic base64(<project id>:<public key>)` (sent by the Warden agent; also Loki clients' `basic_auth`,
  Fluent Bit `http_user`/`http_passwd`, a `https://<id>:<key>@host/...` URL);
- `Authorization: Bearer <public key>` or `X-Warden-Key: <public key>`;
- `X-Sentry-Auth` / `?sentry_key=` like the Sentry endpoints.
Bodies: Loki protobuf (snappy block compressed) or JSON (optionally gzip/deflate); OTLP JSON or protobuf.
Success is `204` (Loki) / `200 {}` (OTLP, like the collector).
"""

import base64
import binascii
import json
import logging

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from ingest.auth import authenticate, key_from_request
from ingest.body import decompress, read_body
from ingest.errors import BadRequest, IngestError, NotFound, Unauthorized
from ingest.hooks import IngestContext
from orgs.models import ProjectKey

from . import protobuf
from .ingestion import store
from .normalize import otlp_json_to_batches, parse_loki_json, parse_loki_proto, parse_otlp

logger = logging.getLogger("warden.logs")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "authorization, content-type, content-encoding, x-warden-key, x-scope-orgid",
    "Access-Control-Max-Age": "86400",
}


def _respond(response: HttpResponse) -> HttpResponse:
    for key, value in CORS_HEADERS.items():
        response[key] = value
    return response


def _error(detail: str, status: int, headers: dict | None = None) -> HttpResponse:
    response = JsonResponse({"detail": detail}, status=status)
    for key, value in (headers or {}).items():
        response[key] = value
    if status == 401:
        response["WWW-Authenticate"] = 'Basic realm="warden"'
    return _respond(response)


def _key_by_public_key(public_key: str) -> ProjectKey:
    key = ProjectKey.objects.filter(public_key=(public_key or "").strip().lower()).only("project_id").first()
    if key is None:
        raise Unauthorized("Clave pública inválida.")
    return authenticate(key.project_id, public_key.strip().lower())


def authenticate_push(request) -> ProjectKey:
    """The active project key of the request (see module docstring) or Unauthorized / NotFound."""
    header = request.headers.get("Authorization", "").strip()
    scheme, _, credentials = header.partition(" ")
    scheme = scheme.lower()
    if scheme == "basic" and credentials:
        try:
            decoded = base64.b64decode(credentials.strip(), validate=True).decode("utf-8")
        except (binascii.Error, ValueError):
            raise Unauthorized("Credenciales Basic inválidas.") from None
        user, _, password = decoded.partition(":")
        user, password = user.strip(), password.strip()
        if user.isdecimal():
            return authenticate(int(user), password or None)
        # `<key>:` or `<anything>:<key>`.
        return _key_by_public_key(user if not password else password)
    if scheme == "bearer" and credentials:
        return _key_by_public_key(credentials)
    warden_key = request.headers.get("X-Warden-Key", "").strip()
    if warden_key:
        return _key_by_public_key(warden_key)
    sentry_key = key_from_request(request)
    if sentry_key:
        return _key_by_public_key(sentry_key)
    raise Unauthorized("Falta la autenticación: usa Basic (id del proyecto y clave pública) o Bearer <clave>.")


def _context(request, key: ProjectKey) -> IngestContext:
    # No client IP: log pushes come from agents and the IP is never stored.
    return IngestContext(
        project=key.project, key=key, client_ip=None, user_agent=request.headers.get("User-Agent", "")[:200]
    )


def _read(request) -> tuple[bytes, str]:
    """Raw body decoded per Content-Encoding (gzip/deflate/br; `snappy` is handled by the caller)."""
    raw = read_body(request, settings.WARDEN_MAX_BODY_SIZE)
    encoding = request.headers.get("Content-Encoding", "").strip().lower()
    if encoding == "snappy":
        return protobuf.snappy_decompress(raw, settings.WARDEN_MAX_DECOMPRESSED_SIZE), "snappy"
    return decompress(raw, encoding, settings.WARDEN_MAX_DECOMPRESSED_SIZE), encoding


def _is_protobuf(request) -> bool:
    content_type = request.headers.get("Content-Type", "").split(";")[0].strip().lower()
    return content_type in {"application/x-protobuf", "application/protobuf", "application/vnd.google.protobuf"}


def _json_body(body: bytes):
    try:
        return json.loads(body)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadRequest("JSON inválido.") from exc


def _loki_push(request) -> HttpResponse:
    key = authenticate_push(request)
    scope = request.headers.get("X-Scope-OrgID", "").strip()
    if scope.isdecimal() and int(scope) != key.project_id:
        raise Unauthorized("X-Scope-OrgID no coincide con el proyecto de la clave.")
    body, encoding = _read(request)
    if _is_protobuf(request):
        if encoding != "snappy":
            # Loki's protobuf push is always snappy block compressed.
            body = protobuf.snappy_decompress(body, settings.WARDEN_MAX_DECOMPRESSED_SIZE)
        try:
            streams = protobuf.decode_push_request(body)
        except protobuf.DecodeError as exc:
            raise BadRequest(f"Protobuf de Loki inválido: {exc}") from exc
        records, rejected = parse_loki_proto(streams)
    else:
        records, rejected = parse_loki_json(_json_body(body))
    result = store(_context(request, key), records, "loki", rejected)
    response = HttpResponse(status=204)
    if result.rejected:
        response["X-Warden-Rejected-Lines"] = str(result.rejected)
    return _respond(response)


def _otlp_logs(request, project_id: int | None = None) -> HttpResponse:
    key = authenticate_push(request)
    if project_id is not None and key.project_id != int(project_id):
        raise Unauthorized("Clave pública inválida para este proyecto.")
    body, _ = _read(request)
    if _is_protobuf(request):
        try:
            batches = protobuf.decode_otlp_logs(body)
        except protobuf.DecodeError as exc:
            raise BadRequest(f"Protobuf OTLP inválido: {exc}") from exc
    else:
        batches = otlp_json_to_batches(_json_body(body))
    result = store(_context(request, key), parse_otlp(batches, timezone.now()), "otlp")
    if _is_protobuf(request):
        # An empty ExportLogsServiceResponse.
        return _respond(HttpResponse(b"", status=200, content_type="application/x-protobuf"))
    payload: dict = {}
    if result.rejected:
        payload["partialSuccess"] = {"rejectedLogRecords": str(result.rejected)}
    return _respond(JsonResponse(payload, status=200))


def _dispatch(request, handler, **kwargs) -> HttpResponse:
    if request.method == "OPTIONS":
        return _respond(HttpResponse(status=200))
    if request.method != "POST":
        response = _error("Método no permitido.", 405)
        response["Allow"] = "POST, OPTIONS"
        return response
    try:
        return handler(request, **kwargs)
    except NotFound:
        return _error("Proyecto no encontrado.", 401)
    except IngestError as exc:
        return _error(exc.detail, exc.status, getattr(exc, "headers", None))
    except Exception:
        logger.exception("unexpected log push failure")
        return _error("Error interno al procesar los logs.", 500)


@csrf_exempt
def loki_push_view(request):
    return _dispatch(request, _loki_push)


@csrf_exempt
def otlp_logs_view(request, project_id=None):
    return _dispatch(request, _otlp_logs, project_id=project_id)


@csrf_exempt
def loki_ready_view(request):
    """`GET /loki/ready` and `/loki/api/v1/status/buildinfo`: some agents/tools probe them."""
    if request.path.endswith("buildinfo"):
        return JsonResponse({"version": "2.9.0", "revision": "warden", "branch": "warden"})
    return HttpResponse("ready", content_type="text/plain")
