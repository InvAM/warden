"""Public (DSN-authenticated) feedback endpoints, outside the session-auth web API.

- `GET/POST /api/embed/error-page/?dsn=...&eventId=...`: the crash-report dialog that
  `Sentry.showReportDialog()` injects with a <script> tag (and the POST its form sends).
- `POST /api/0/projects/{org}/{project}/user-feedback/` with `Authorization: DSN <dsn>` (Sentry's user
  feedback API used by older SDKs and server-side code).
"""

import json
import logging
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from django.http import HttpResponse, JsonResponse
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt

from ingest.auth import authenticate
from ingest.body import read_body
from ingest.errors import BadRequest, IngestError, Unauthorized
from ingest.normalize import normalize_event_id
from ingest.views import client_ip
from issues.views import short_id
from warden.api import iso

from .models import FeedbackSource
from .services import FeedbackInput, InvalidFeedback, check_rate, store_feedback, validate_report

logger = logging.getLogger("warden.feedback")

MAX_POST_BODY = 64 * 1024
_SCRIPT = (Path(__file__).parent / "error_page.js").read_text(encoding="utf-8")

TEXTS = {
    "es": {
        "title": "Parece que tenemos un problema.",
        "subtitle": "Nuestro equipo ya fue notificado.",
        "subtitle2": "Si quieres ayudarnos, cuéntanos qué pasó.",
        "labelName": "Nombre",
        "labelEmail": "Correo electrónico",
        "labelComments": "¿Qué pasó?",
        "commentsPlaceholder": "Hice clic en «Pagar» y apareció un error…",
        "labelClose": "Cerrar",
        "labelSubmit": "Enviar reporte",
        "errorGeneric": "Ocurrió un error al enviar tu reporte. Inténtalo de nuevo.",
        "errorFormEntry": "Algunos campos no son válidos. Corrígelos e inténtalo de nuevo.",
        "successMessage": "Tu comentario fue enviado. ¡Gracias!",
    },
    "en": {
        "title": "It looks like we're having issues.",
        "subtitle": "Our team has been notified.",
        "subtitle2": "If you'd like to help, tell us what happened below.",
        "labelName": "Name",
        "labelEmail": "Email",
        "labelComments": "What happened?",
        "commentsPlaceholder": "I clicked on 'Pay' and an error appeared…",
        "labelClose": "Close",
        "labelSubmit": "Submit Crash Report",
        "errorGeneric": "An unknown error occurred while submitting your report. Please try again.",
        "errorFormEntry": "Some fields were invalid. Please correct the errors and try again.",
        "successMessage": "Your feedback has been sent. Thank you!",
    },
}

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "authorization, content-type",
    "Access-Control-Max-Age": "86400",
}


def _cors(response: HttpResponse) -> HttpResponse:
    for key, value in CORS.items():
        response[key] = value
    return response


def _error(exc: IngestError) -> HttpResponse:
    data = {"detail": exc.detail}
    if isinstance(exc, InvalidFeedback) and exc.errors:
        data["errors"] = exc.errors
    response = _cors(JsonResponse(data, status=exc.status))
    for name, value in getattr(exc, "headers", {}).items():
        response[name] = value
    return response


def key_for_dsn(dsn: str | None):
    """Return the active ProjectKey of a DSN string (`{scheme}://{key}@{host}/{project_id}`)."""
    if not dsn:
        raise Unauthorized("Falta la DSN.")
    try:
        parts = urlsplit(dsn.strip())
        public_key = parts.username
        project_id = int(parts.path.rstrip("/").rsplit("/", 1)[-1])
    except (ValueError, TypeError):
        raise Unauthorized("DSN inválida.") from None
    return authenticate(project_id, public_key)


def _lang(value: str | None) -> str:
    return "en" if (value or "").lower().startswith("en") else "es"


def _dialog_config(request, key, event_id: str) -> dict:
    params = request.GET
    text = dict(TEXTS[_lang(params.get("lang"))])
    for name in TEXTS["es"]:
        override = params.get(name)
        if override:
            text[name] = override[:300]
    endpoint = request.build_absolute_uri(request.path) + "?" + urlencode({"dsn": key.dsn, "eventId": event_id})
    return {
        "endpoint": endpoint,
        "eventId": event_id,
        "name": (params.get("name") or "")[:128],
        "email": (params.get("email") or "")[:254],
        "text": text,
    }


def _script(config: dict) -> str:
    # JSON is not HTML-safe inside a <script> element nor fully JS-safe (U+2028/9): escape those.
    payload = (
        json.dumps(config, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )
    return _SCRIPT.replace("/*WARDEN_CONFIG*/ {}", payload, 1)


def _html_page(config: dict) -> str:
    return (
        '<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>{title}</title></head><body style="margin:0;background:#FAFAFA">'
        "<script>{script}</script></body></html>"
    ).format(lang="es", title=escape(config["text"]["title"]), script=_script(config))


def _form_data(request) -> dict:
    body = read_body(request, MAX_POST_BODY)
    if request.content_type == "application/json":
        try:
            data = json.loads(body or b"{}")
        except (UnicodeDecodeError, ValueError):
            raise BadRequest("JSON inválido.") from None
        if not isinstance(data, dict):
            raise BadRequest("El cuerpo debe ser un objeto JSON.")
        return data
    try:
        parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError:
        raise BadRequest("Formulario inválido.") from None
    return {k: v[0] for k, v in parsed.items()}


@csrf_exempt
def error_page_view(request):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=200))
    if request.method not in ("GET", "POST"):
        response = _cors(JsonResponse({"detail": "Método no permitido."}, status=405))
        response["Allow"] = "GET, POST, OPTIONS"
        return response
    try:
        key = key_for_dsn(request.GET.get("dsn"))
        event_id = normalize_event_id(request.GET.get("eventId"))
        if not event_id:
            raise BadRequest("Falta el parámetro eventId o no es válido.")
        if request.method == "GET":
            config = _dialog_config(request, key, event_id)
            if request.GET.get("format") == "html":
                response = HttpResponse(_html_page(config), content_type="text/html; charset=utf-8")
            else:
                response = HttpResponse(_script(config), content_type="application/javascript; charset=utf-8")
            response["Cache-Control"] = "private, no-store"
            return _cors(response)

        data = _form_data(request)
        name, email, comments = validate_report(
            data.get("name"), data.get("email"), data.get("comments"), require_name=True
        )
        check_rate(client_ip(request), key.public_key)
        store_feedback(
            key.project,
            FeedbackInput(
                source=FeedbackSource.CRASH_REPORT,
                message=comments,
                name=name,
                email=email,
                event_id=event_id,
                url=request.headers.get("Referer", ""),
                user_agent=request.headers.get("User-Agent", ""),
            ),
        )
        return _cors(JsonResponse({}))
    except IngestError as exc:
        return _error(exc)


def _dsn_from_authorization(request) -> str | None:
    raw = request.headers.get("Authorization", "").strip()
    scheme, _, value = raw.partition(" ")
    if scheme.lower() != "dsn":
        return None
    return value.strip() or None


@csrf_exempt
def user_feedback_api_view(request, org, project):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=200))
    if request.method != "POST":
        response = _cors(JsonResponse({"detail": "Método no permitido."}, status=405))
        response["Allow"] = "POST, OPTIONS"
        return response
    try:
        key = key_for_dsn(_dsn_from_authorization(request))
        project_obj = key.project
        if project_obj.slug != project or project_obj.organization.slug != org:
            return _cors(JsonResponse({"detail": "Proyecto no encontrado."}, status=404))
        data = _form_data(request)
        event_id = normalize_event_id(data.get("event_id") or data.get("eventId"))
        if not event_id:
            raise InvalidFeedback("Falta event_id o no es válido.", {"event_id": "Falta event_id o no es válido."})
        name, email, comments = validate_report(
            data.get("name"), data.get("email"), data.get("comments"), require_name=False
        )
        check_rate(client_ip(request), key.public_key)
        feedback = store_feedback(
            project_obj,
            FeedbackInput(
                source=FeedbackSource.API,
                message=comments,
                name=name,
                email=email,
                event_id=event_id,
                user_agent=request.headers.get("User-Agent", ""),
            ),
        )
        issue = feedback.issue
        # Same shape as Sentry's UserReport serializer (camelCase), plus Warden's issue reference.
        return _cors(
            JsonResponse(
                {
                    "id": str(feedback.pk),
                    "eventID": feedback.event_id,
                    "name": feedback.name,
                    "email": feedback.email,
                    "comments": feedback.message,
                    "dateCreated": iso(feedback.created_at),
                    "user": None,
                    "event": {"id": feedback.event_id, "eventID": feedback.event_id},
                    "issue": {"id": issue.pk, "shortId": short_id(issue, project_obj)} if issue else None,
                }
            )
        )
    except IngestError as exc:
        return _error(exc)
