"""Scores of AI runs: what the app's end users (👍/👎, a 0..1 rating, an evaluation) and the team thought of a run.

Apps send them to `POST /api/<project_id>/ai/score/` with the DSN public key (`X-Sentry-Auth`, `?sentry_key=` or
`Authorization: Bearer <key>`), usually right after showing the agent's answer:

    {"trace_id": "<32 hex>", "value": true, "name": "usuario", "comment": "No encontró mi pedido"}

`value` is a boolean (👍/👎), "up"/"down", or a number from 0 to 1. `span_id` (16 hex) scores one step of the run
instead of the whole run. Sending the same (trace, span, name) again replaces the previous score, so a user changing
their vote does not count twice. The comment is typed by an end user: it goes through the project's privacy
scrubbing before it is stored, and is capped at 1000 characters. Scores never carry prompts or answers.

The key is public (it ships with browser apps), so writes are capped per project and minute (`SCORE_RATE_PER_MINUTE`).
"""

import json
import logging
import re
from collections import defaultdict
from datetime import timedelta

from django.db.models import Avg, Count, Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from ingest.auth import authenticate, key_from_request
from ingest.body import decompress, read_body
from ingest.errors import IngestError
from ingest.hooks import DropEvent, IngestContext, run_payload_scrubbers

from .models import RunScore, ScoreSource

logger = logging.getLogger("warden.performance")

MAX_BODY = 16 * 1024
MAX_COMMENT = 1000
SCORE_RATE_PER_MINUTE = 600
DEFAULT_NAME = "usuario"
TEAM_NAME = "equipo"
NEGATIVE_BELOW = 0.5

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_NAME = re.compile(r"^[\w.:-]{1,64}$")
_TRUE = {"up", "positive", "good", "si", "sí", "yes", "👍"}
_FALSE = {"down", "negative", "bad", "no", "👎"}

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "x-sentry-auth, authorization, content-type, content-encoding",
    "Access-Control-Max-Age": "86400",
}


class ScoreError(Exception):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def parse_value(raw) -> float:
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    if isinstance(raw, int | float):
        if not 0 <= raw <= 1:
            raise ScoreError("`value` debe estar entre 0 y 1 (o ser true / false).")
        return float(raw)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _TRUE:
            return 1.0
        if text in _FALSE:
            return 0.0
        try:
            return parse_value(float(text))
        except ValueError:
            pass
    raise ScoreError('`value` debe ser true / false, "up" / "down" o un número entre 0 y 1.')


def normalize_trace_id(raw) -> str:
    text = str(raw or "").replace("-", "").strip().lower()
    if not _HEX32.match(text):
        raise ScoreError("`trace_id` debe tener 32 caracteres hexadecimales (el trace id del SDK).")
    return text


def normalize_span_id(raw) -> str:
    if raw in (None, ""):
        return ""
    text = str(raw).strip().lower()
    if not _HEX16.match(text):
        raise ScoreError("`span_id` debe tener 16 caracteres hexadecimales.")
    return text


def scrub_comment(project, comment) -> str:
    """The end user's words, through the project's privacy rules. Empty when the scrubber drops it."""
    text = str(comment or "").replace("\x00", "").strip()[:MAX_COMMENT]
    if not text:
        return ""
    payload = {"message": text}
    try:
        run_payload_scrubbers(IngestContext(project=project), "ai_score", payload)
    except DropEvent:
        return ""
    return str(payload.get("message") or "")[:MAX_COMMENT]


def store_app_score(project, payload: dict) -> RunScore:
    if not isinstance(payload, dict):
        raise ScoreError("El cuerpo debe ser un objeto JSON.")
    trace_id = normalize_trace_id(payload.get("trace_id") or payload.get("traceId"))
    span_id = normalize_span_id(payload.get("span_id") or payload.get("spanId"))
    name = str(payload.get("name") or DEFAULT_NAME).strip()
    if not _NAME.match(name) or name == TEAM_NAME:
        raise ScoreError("`name` admite hasta 64 letras, números, «_», «.», «:» o «-» (y no puede ser «equipo»).")
    value = parse_value(payload.get("value"))
    now = timezone.now()
    recent = RunScore.objects.filter(
        project=project, source=ScoreSource.APP, updated_at__gte=now - timedelta(minutes=1)
    )
    if recent.count() >= SCORE_RATE_PER_MINUTE:
        raise ScoreError("Demasiadas opiniones en el último minuto para este proyecto.", 429)
    comment = scrub_comment(project, payload.get("comment"))
    environment = str(payload.get("environment") or "")[:64]
    score, _ = RunScore.objects.update_or_create(
        project=project,
        trace_id=trace_id,
        span_id=span_id,
        name=name,
        source=ScoreSource.APP,
        defaults={"value": value, "comment": comment, "environment": environment, "updated_at": now},
        create_defaults={
            "value": value,
            "comment": comment,
            "environment": environment,
            "created_at": now,
            "updated_at": now,
        },
    )
    return score


def _json(data: dict, status: int) -> HttpResponse:
    response = JsonResponse(data, status=status)
    for key, value in CORS_HEADERS.items():
        response[key] = value
    return response


def _bearer(request) -> str | None:
    header = request.headers.get("Authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else None


@csrf_exempt
def score_ingest_view(request, project_id):
    if request.method == "OPTIONS":
        return _json({}, 200)
    if request.method != "POST":
        response = _json({"detail": "Método no permitido."}, 405)
        response["Allow"] = "POST, OPTIONS"
        return response
    try:
        key = authenticate(int(project_id), key_from_request(request) or _bearer(request))
        raw = decompress(read_body(request, MAX_BODY), request.headers.get("Content-Encoding", ""), MAX_BODY)
        try:
            payload = json.loads(raw or b"{}")
        except (UnicodeDecodeError, ValueError):
            raise ScoreError("JSON inválido.") from None
        score = store_app_score(key.project, payload)
    except IngestError as exc:
        return _json({"detail": exc.detail}, exc.status)
    except ScoreError as exc:
        return _json({"detail": exc.detail}, exc.status)
    except Exception:
        logger.exception("unexpected AI score failure for project %s", project_id)
        return _json({"detail": "Error interno al guardar la opinión."}, 500)
    return _json({"id": score.pk}, 202)


# --- reading -----------------------------------------------------------------------------------


def empty_summary() -> dict:
    return {"count": 0, "positive": 0, "negative": 0, "average": None}


def summaries(project, trace_ids) -> dict[str, dict]:
    """Per trace: how many scores, 👍 (≥ 0.5) / 👎 (< 0.5) and the average value."""
    out: dict[str, dict] = defaultdict(empty_summary)
    rows = (
        RunScore.objects.filter(project=project, trace_id__in=list(set(trace_ids)))
        .values("trace_id")
        .annotate(
            count=Count("id"),
            negative=Count("id", filter=Q(value__lt=NEGATIVE_BELOW)),
            average=Avg("value"),
        )
    )
    for row in rows:
        out[row["trace_id"]] = {
            "count": row["count"],
            "negative": row["negative"],
            "positive": row["count"] - row["negative"],
            "average": round(row["average"], 3) if row["average"] is not None else None,
        }
    return out


def score_dict(score: RunScore, user=None) -> dict:
    author = score.author
    return {
        "id": score.pk,
        "name": score.name,
        "value": score.value,
        "comment": score.comment,
        "source": score.source,
        "spanId": score.span_id or None,
        "environment": score.environment or None,
        "author": {"name": author.name or author.email, "email": author.email} if author else None,
        "mine": bool(user and author and author.pk == user.pk),
        "createdAt": score.created_at.isoformat(),
        "updatedAt": score.updated_at.isoformat(),
    }


def negative_trace_ids(project):
    return RunScore.objects.filter(project=project, value__lt=NEGATIVE_BELOW).values("trace_id")
