"""Sentry-compatible ingestion endpoints (`/api/<project_id>/envelope/` and `/api/<project_id>/store/`).

Plain Django views: no session, no CSRF, open CORS. Authentication is the DSN public key.
"""

import base64
import binascii
import logging
import zlib

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .auth import authenticate, key_from_dsn, key_from_request
from .body import decompress, read_body
from .envelope import load_event_payload, parse_envelope
from .errors import IngestError, PayloadTooLarge
from .hooks import DropEvent, IngestContext, item_handler, run_event_filters, run_payload_scrubbers
from .normalize import new_event_id, normalize_event_id
from .processing import process_event
from .ratelimit import consume

logger = logging.getLogger("warden.ingest")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "x-sentry-auth, content-type, content-encoding, sentry-trace, baggage",
    "Access-Control-Expose-Headers": "x-sentry-rate-limits, retry-after",
    "Access-Control-Max-Age": "86400",
}


def _with_cors(response: HttpResponse) -> HttpResponse:
    for key, value in CORS_HEADERS.items():
        response[key] = value
    return response


def _json(data: dict, status: int = 200) -> HttpResponse:
    return _with_cors(JsonResponse(data, status=status))


def client_ip(request) -> str | None:
    if settings.TRUST_PROXY:
        real_ip = request.headers.get("X-Real-IP", "").strip()
        if real_ip:
            return real_ip
        forwarded = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
        if forwarded:
            # The right-most entry is the one appended by our own proxy.
            return forwarded[-1]
    return request.META.get("REMOTE_ADDR") or None


def _read_decompressed(request) -> bytes:
    raw = read_body(request, settings.WARDEN_MAX_BODY_SIZE)
    return decompress(raw, request.headers.get("Content-Encoding", ""), settings.WARDEN_MAX_DECOMPRESSED_SIZE)


def _handle_envelope(request, project_id: int) -> HttpResponse:
    public_key = key_from_request(request)
    key = authenticate(project_id, public_key) if public_key else None
    body = _read_decompressed(request)
    envelope = parse_envelope(body, settings.WARDEN_MAX_EVENT_SIZE)
    if key is None:
        key = authenticate(project_id, key_from_dsn(envelope.headers.get("dsn")))

    header_event_id = normalize_event_id(envelope.headers.get("event_id"))
    ctx = _context(request, key, envelope.headers)
    # Payloads are all decoded first so a malformed item rejects the envelope as a whole.
    events = [load_event_payload(item.payload) for item in envelope.items if item.type == "event"]
    kept = _apply_filters(ctx, events)
    if kept:
        consume(key.project, len(kept))
    response_id = None
    for payload in kept:
        # The envelope header's event_id belongs to the (first) event item.
        event_id = header_event_id if response_id is None else None
        result = process_event(key.project, payload, event_id=event_id, client_ip=ctx.client_ip, ctx=ctx)
        response_id = response_id or result.event_id
    # Other item types go to the feature apps that registered a handler; the rest are ignored.
    for item in envelope.items:
        handler = item_handler(item.type) if item.type != "event" else None
        if handler is not None:
            try:
                handler(ctx, item)
            except DropEvent as exc:
                logger.debug("%s item dropped: %s (project %s)", item.type, exc.reason, ctx.project.pk)
    return _json({"id": response_id or header_event_id or new_event_id()})


def _context(request, key, envelope_headers: dict | None = None) -> IngestContext:
    return IngestContext(
        project=key.project,
        key=key,
        client_ip=client_ip(request),
        remote_addr=client_ip(request),
        user_agent=request.headers.get("User-Agent", ""),
        envelope_headers=envelope_headers or {},
    )


def _apply_filters(ctx: IngestContext, events: list[dict]) -> list[dict]:
    kept = []
    for payload in events:
        try:
            run_event_filters(ctx, payload)
            run_payload_scrubbers(ctx, "event", payload)
        except DropEvent as exc:
            logger.debug("event dropped: %s (project %s)", exc.reason, ctx.project.pk)
            continue
        kept.append(payload)
    return kept


def _decode_legacy_store_body(body: bytes) -> bytes:
    """Very old SDKs post base64(zlib(json)) to /store/."""
    stripped = body.lstrip()
    if not stripped or stripped[:1] in (b"{", b"["):
        return body
    try:
        decoded = base64.b64decode(stripped, validate=False)
    except (binascii.Error, ValueError):
        return body
    try:
        decompressor = zlib.decompressobj()
        inflated = decompressor.decompress(decoded, settings.WARDEN_MAX_EVENT_SIZE + 1)
    except zlib.error:
        return decoded
    if len(inflated) > settings.WARDEN_MAX_EVENT_SIZE or decompressor.unconsumed_tail:
        raise PayloadTooLarge("El evento supera el tamaño máximo permitido (1 MB).")
    return inflated


def _handle_store(request, project_id: int) -> HttpResponse:
    key = authenticate(project_id, key_from_request(request))
    body = _read_decompressed(request)
    body = _decode_legacy_store_body(body)
    if len(body) > settings.WARDEN_MAX_EVENT_SIZE:
        raise PayloadTooLarge("El evento supera el tamaño máximo permitido (1 MB).")
    payload = load_event_payload(body)
    ctx = _context(request, key)
    if not _apply_filters(ctx, [payload]):
        return _json({"id": normalize_event_id(payload.get("event_id")) or new_event_id()})
    consume(key.project, 1)
    result = process_event(key.project, payload, client_ip=ctx.client_ip, ctx=ctx)
    return _json({"id": result.event_id})


def _dispatch(request, project_id: int, handler) -> HttpResponse:
    if request.method == "OPTIONS":
        return _with_cors(HttpResponse(status=200))
    if request.method != "POST":
        response = _json({"detail": "Método no permitido."}, status=405)
        response["Allow"] = "POST, OPTIONS"
        return response
    try:
        return handler(request, int(project_id))
    except IngestError as exc:
        response = _json({"detail": exc.detail}, status=exc.status)
        for name, value in getattr(exc, "headers", {}).items():
            response[name] = value
        return response
    except Exception:
        logger.exception("unexpected ingestion failure for project %s", project_id)
        return _json({"detail": "Error interno al procesar el evento."}, status=500)


@csrf_exempt
def envelope_view(request, project_id):
    return _dispatch(request, project_id, _handle_envelope)


@csrf_exempt
def store_view(request, project_id):
    return _dispatch(request, project_id, _handle_store)
