"""`POST /agent/v1/metrics`: server metrics from warden-agent (gzip JSON, see docs/features/servers.md).

Authenticated exactly like the log push (`logs.push.authenticate_push`): `Authorization: Basic base64(<project id>:
<public key>)`, Bearer / X-Warden-Key / X-Sentry-Auth with the public key. `204` on success (also for an empty
`samples` list, which `warden_agent.py --check` uses to test the key).
"""

import json
import logging

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt

from ingest.body import decompress, read_body
from ingest.errors import BadRequest, IngestError, NotFound
from ingest.hooks import DropEvent, IngestContext
from logs.push import _error, _respond, authenticate_push

from . import conf
from .alerting import queue_restarts
from .ingestion import store

logger = logging.getLogger("warden.servers")


def _metrics(request) -> HttpResponse:
    key = authenticate_push(request)
    raw = read_body(request, conf.max_body())
    body = decompress(raw, request.headers.get("Content-Encoding", "").strip().lower(), conf.max_body())
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadRequest("JSON inválido.") from exc
    if isinstance(data, dict) and not data.get("samples") and "host" not in data:
        return _respond(HttpResponse(status=204))  # `--check`: the key is valid
    ctx = IngestContext(
        project=key.project, key=key, client_ip=None, user_agent=request.headers.get("User-Agent", "")[:200]
    )
    try:
        result = store(ctx, data)
    except DropEvent:
        # A privacy scrubber failed: nothing is stored (fail closed); the agent must not retry.
        logger.warning("server metrics of project %s dropped: scrubber failure", key.project_id)
        response = HttpResponse(status=204)
        response["X-Warden-Dropped"] = "scrub"
        return _respond(response)
    if result.restarts:
        queue_restarts(result.restarts)
    response = HttpResponse(status=204)
    if result.skipped:
        response["X-Warden-Skipped-Points"] = str(result.skipped)
    return _respond(response)


@csrf_exempt
def metrics_push_view(request):
    if request.method == "OPTIONS":
        return _respond(HttpResponse(status=200))
    if request.method != "POST":
        response = _error("Método no permitido.", 405)
        response["Allow"] = "POST, OPTIONS"
        return response
    try:
        return _metrics(request)
    except NotFound:
        return _error("Proyecto no encontrado.", 401)
    except IngestError as exc:
        return _error(exc.detail, exc.status, getattr(exc, "headers", None))
    except Exception:
        logger.exception("unexpected server metrics failure")
        return _error("Error interno al procesar las métricas.", 500)
