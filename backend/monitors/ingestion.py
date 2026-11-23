"""Check-in ingestion: the `check_in` envelope item and Sentry's HTTP cron endpoints.

- Envelope: `{"type": "check_in"}` items sent by `sentry_sdk.crons.monitor`, `capture_checkin`,
  `Sentry.withMonitor` / `Sentry.captureCheckIn`. Invalid check-ins are logged and dropped (the envelope still
  gets 200, like Sentry).
- HTTP: `GET|POST /api/<project_id>/cron/<monitor_slug>/<public_key>/?status=...&check_in_id=&environment=&duration=`
  and `/api/<project_id>/cron/<monitor_slug>/` with the key in `X-Sentry-Auth` / `?sentry_key=`. A POST with
  `Content-Type: application/json` sends the whole check-in as JSON (including `monitor_config`). Answers
  `202 {"id": "<check_in_id>"}`.
"""

import json
import logging

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from ingest.auth import authenticate, key_from_request
from ingest.body import decompress, read_body
from ingest.errors import IngestError

from .checkins import CheckInError, process_checkin

logger = logging.getLogger("warden.monitors")

MAX_CHECKIN_SIZE = 64 * 1024
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "x-sentry-auth, content-type, content-encoding, sentry-trace, baggage",
    "Access-Control-Max-Age": "86400",
}


def handle_checkin_item(ctx, item) -> None:
    """Envelope item handler registered for `check_in`."""
    try:
        if len(item.payload) > MAX_CHECKIN_SIZE:
            raise CheckInError("Check-in demasiado grande.")
        try:
            payload = json.loads(item.payload)
        except (UnicodeDecodeError, ValueError):
            raise CheckInError("JSON inválido en el check-in.") from None
        process_checkin(ctx.project, payload)
    except CheckInError as exc:
        logger.info("check-in dropped (project %s): %s", ctx.project.pk, exc.detail)


def _json(data: dict, status: int) -> HttpResponse:
    response = JsonResponse(data, status=status)
    for key, value in CORS_HEADERS.items():
        response[key] = value
    return response


def _payload_from_request(request, monitor_slug: str) -> dict:
    payload: dict = {}
    content_type = request.headers.get("Content-Type", "").lower()
    if request.method == "POST" and content_type.startswith("application/json"):
        raw = read_body(request, MAX_CHECKIN_SIZE)
        raw = decompress(raw, request.headers.get("Content-Encoding", ""), MAX_CHECKIN_SIZE)
        if raw.strip():
            try:
                payload = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                raise CheckInError("JSON inválido en el check-in.") from None
            if not isinstance(payload, dict):
                raise CheckInError("El check-in debe ser un objeto JSON.")
    for name in ("status", "check_in_id", "environment", "duration"):
        if name not in payload and request.GET.get(name) not in (None, ""):
            payload[name] = request.GET[name]
    payload["monitor_slug"] = monitor_slug
    return payload


@csrf_exempt
def cron_checkin_view(request, project_id, monitor_slug, public_key=None):
    if request.method == "OPTIONS":
        response = HttpResponse(status=200)
        for key, value in CORS_HEADERS.items():
            response[key] = value
        return response
    if request.method not in ("GET", "POST"):
        response = _json({"detail": "Método no permitido."}, 405)
        response["Allow"] = "GET, POST, OPTIONS"
        return response
    try:
        key = authenticate(int(project_id), public_key or key_from_request(request))
        payload = _payload_from_request(request, monitor_slug)
        checkin = process_checkin(key.project, payload)
    except IngestError as exc:
        return _json({"detail": exc.detail}, exc.status)
    except CheckInError as exc:
        return _json({"detail": exc.detail}, exc.status)
    except Exception:
        logger.exception("unexpected check-in failure for project %s", project_id)
        return _json({"detail": "Error interno al procesar el check-in."}, 500)
    if checkin is None:
        return _json({"id": None, "detail": "El monitor está pausado; check-in ignorado."}, 202)
    return _json({"id": checkin.check_in_id.hex}, 202)
