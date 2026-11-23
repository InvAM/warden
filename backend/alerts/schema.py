"""Validation and normalization of alert rule conditions, filters and actions.

They are stored as JSON exactly in their API shape (camelCase keys):

Conditions (rule `match` = all / any):
    {"type": "first_seen"}                      the issue was created by this event
    {"type": "regression"}                      a resolved issue became unresolved
    {"type": "reappeared"}                      an ignored issue received an event
    {"type": "event_frequency", "value": 100, "interval": "1h"}      issue has > value events in interval
    {"type": "event_unique_users", "value": 10, "interval": "1d"}    issue has > value users in interval

Filters (rule `filterMatch` = all / any):
    {"type": "environment", "value": "production"}
    {"type": "level", "match": "gte" | "eq" | "lte", "value": "error"}
    {"type": "tag", "key": "browser", "match": "eq" | "ne" | "contains" | "starts_with" | "is_set" | "not_set",
     "value": "Chrome"}
    {"type": "release", "value": "2.1"}         release contains the text
    {"type": "issue_age", "comparison": "older" | "newer", "value": 3, "unit": "minute" | "hour" | "day" | "week"}
    {"type": "issue_category", "value": "error" | "message"}

Actions:
    {"type": "email", "target": "all_members"}
    {"type": "email", "target": "members", "userIds": [1, 2]}
    {"type": "email", "target": "emails", "emails": ["oncall@pattern.pe"]}
    {"type": "slack" | "webhook" | "discord", "url": "https://..."}
    {"type": "teams", "url": "https://...", "format": "adaptive" | "messagecard"}
"""

from datetime import timedelta
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import EmailValidator, URLValidator

from issues.models import LEVELS

from .models import MatchMode

INTERVALS: dict[str, timedelta] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "1d": timedelta(days=1),
}
# Metric alert windows, in minutes.
TIME_WINDOWS = [1, 5, 15, 60, 1440]
AGE_UNITS: dict[str, timedelta] = {
    "minute": timedelta(minutes=1),
    "hour": timedelta(hours=1),
    "day": timedelta(days=1),
    "week": timedelta(weeks=1),
}
CONDITION_TYPES = ["first_seen", "regression", "reappeared", "event_frequency", "event_unique_users"]
FILTER_TYPES = ["environment", "level", "tag", "release", "issue_age", "issue_category"]
ACTION_TYPES = ["email", "slack", "webhook", "teams", "discord"]
LEVEL_MATCHES = ["gte", "eq", "lte"]
TAG_MATCHES = ["eq", "ne", "contains", "starts_with", "is_set", "not_set"]
EMAIL_TARGETS = ["all_members", "members", "emails"]
TEAMS_FORMATS = ["adaptive", "messagecard"]
WEBHOOK_ACTIONS = {"slack", "webhook", "teams", "discord"}

MAX_ITEMS = 20
MAX_EMAILS = 50
MAX_TEXT = 200
MAX_COUNT = 10_000_000
# Up to 30 days between notifications of the same issue.
MAX_FREQUENCY_MINUTES = 30 * 24 * 60


class SchemaError(ValueError):
    """Invalid rule definition; the message is shown to the user (Spanish)."""


def _dict(item, what: str) -> dict:
    if not isinstance(item, dict):
        raise SchemaError(f"Cada {what} debe ser un objeto.")
    return item


def _list(value, what: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SchemaError(f"`{what}` debe ser una lista.")
    if len(value) > MAX_ITEMS:
        raise SchemaError(f"Demasiados elementos en `{what}` (máximo {MAX_ITEMS}).")
    return value


def _choice(value, choices, message: str) -> str:
    if value not in choices:
        raise SchemaError(message)
    return value


def _text(value, message: str, *, allow_empty: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise SchemaError(message)
    value = str(value).strip()
    if (not value and not allow_empty) or len(value) > MAX_TEXT:
        raise SchemaError(message)
    return value


def _int(value, message: str, minimum: int = 0, maximum: int = MAX_COUNT) -> int:
    if isinstance(value, bool):
        raise SchemaError(message)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise SchemaError(message) from None
    if number != value and not (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
        raise SchemaError(message)
    if not minimum <= number <= maximum:
        raise SchemaError(message)
    return number


def validate_http_url(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError("Ingresa la URL del webhook.")
    value = value.strip()
    if len(value) > 500:
        raise SchemaError("La URL es demasiado larga (máximo 500 caracteres).")
    if not value.lower().startswith(("http://", "https://")):
        raise SchemaError("La URL debe empezar con http:// o https://.")
    try:
        URLValidator(schemes=["http", "https"])(value)
    except DjangoValidationError:
        raise SchemaError("La URL del webhook no es válida.") from None
    return value


def validate_email(value) -> str:
    if not isinstance(value, str):
        raise SchemaError("Correo inválido.")
    value = value.strip().lower()
    try:
        EmailValidator()(value)
    except DjangoValidationError:
        raise SchemaError(f"Correo inválido: {value[:80]}") from None
    return value


def normalize_conditions(value) -> list[dict]:
    out = []
    for raw in _list(value, "conditions"):
        item = _dict(raw, "condición")
        kind = _choice(item.get("type"), CONDITION_TYPES, "Tipo de condición desconocido.")
        if kind in ("event_frequency", "event_unique_users"):
            out.append(
                {
                    "type": kind,
                    "value": _int(item.get("value"), "El umbral de la condición debe ser un entero ≥ 0."),
                    "interval": _choice(item.get("interval"), INTERVALS, "Intervalo inválido (1m, 5m, 15m, 1h o 1d)."),
                }
            )
        else:
            out.append({"type": kind})
    if not out:
        raise SchemaError("Agrega al menos una condición.")
    return out


def normalize_filters(value) -> list[dict]:
    out = []
    for raw in _list(value, "filters"):
        item = _dict(raw, "filtro")
        kind = _choice(item.get("type"), FILTER_TYPES, "Tipo de filtro desconocido.")
        if kind == "environment":
            out.append({"type": kind, "value": _text(item.get("value"), "Indica el entorno del filtro.")})
        elif kind == "level":
            out.append(
                {
                    "type": kind,
                    "match": _choice(item.get("match", "gte"), LEVEL_MATCHES, "Comparación de nivel inválida."),
                    "value": _choice(item.get("value"), LEVELS, "Nivel inválido."),
                }
            )
        elif kind == "tag":
            match = _choice(item.get("match", "eq"), TAG_MATCHES, "Operador de tag inválido.")
            needs_value = match not in ("is_set", "not_set")
            out.append(
                {
                    "type": kind,
                    "key": _text(item.get("key"), "Indica la clave del tag."),
                    "match": match,
                    "value": _text(item.get("value"), "Indica el valor del tag.", allow_empty=not needs_value)
                    if needs_value
                    else "",
                }
            )
        elif kind == "release":
            out.append({"type": kind, "value": _text(item.get("value"), "Indica el texto del release.")})
        elif kind == "issue_age":
            out.append(
                {
                    "type": kind,
                    "comparison": _choice(
                        item.get("comparison"), ["older", "newer"], "Comparación de antigüedad inválida."
                    ),
                    "value": _int(item.get("value"), "La antigüedad debe ser un entero ≥ 0.", 0, 100_000),
                    "unit": _choice(item.get("unit", "day"), AGE_UNITS, "Unidad de antigüedad inválida."),
                }
            )
        else:  # issue_category
            out.append({"type": kind, "value": _choice(item.get("value"), ["error", "message"], "Categoría inválida.")})
    return out


def normalize_actions(value, *, member_ids: set[int] | None = None, require: bool = True) -> list[dict]:
    """`member_ids`: user ids of the organization, to validate `email/members` targets."""
    out = []
    for raw in _list(value, "actions"):
        item = _dict(raw, "acción")
        kind = _choice(item.get("type"), ACTION_TYPES, "Tipo de acción desconocido.")
        if kind == "email":
            target = _choice(item.get("target", "all_members"), EMAIL_TARGETS, "Destinatario de correo inválido.")
            action = {"type": kind, "target": target}
            if target == "members":
                ids = _list(item.get("userIds"), "userIds")
                if len(ids) > MAX_EMAILS:
                    raise SchemaError("Demasiados destinatarios.")
                user_ids = sorted({_int(i, "Miembro inválido.", 1, 2**63 - 1) for i in ids})
                if not user_ids:
                    raise SchemaError("Elige al menos un miembro para el correo.")
                if member_ids is not None and not set(user_ids) <= member_ids:
                    raise SchemaError("Algún destinatario no es miembro de la organización.")
                action["userIds"] = user_ids
            elif target == "emails":
                emails = item.get("emails")
                if not isinstance(emails, list):
                    raise SchemaError("`emails` debe ser una lista.")
                if len(emails) > MAX_EMAILS:
                    raise SchemaError(f"Máximo {MAX_EMAILS} correos por acción.")
                normalized = sorted({validate_email(e) for e in emails})
                if not normalized:
                    raise SchemaError("Agrega al menos un correo.")
                action["emails"] = normalized
            out.append(action)
        else:
            action = {"type": kind, "url": validate_http_url(item.get("url"))}
            if kind == "teams":
                action["format"] = _choice(item.get("format", "adaptive"), TEAMS_FORMATS, "Formato de Teams inválido.")
            out.append(action)
    if require and not out:
        raise SchemaError("Agrega al menos una acción.")
    return out


def normalize_match(value, default: str) -> str:
    if value is None:
        return default
    return _choice(value, MatchMode.values, "`match` debe ser `all` o `any`.")


def normalize_frequency(value) -> int:
    if value is None:
        return 30
    return _int(
        value,
        f"El intervalo entre acciones debe estar entre 0 y {MAX_FREQUENCY_MINUTES} minutos.",
        0,
        MAX_FREQUENCY_MINUTES,
    )


def mask_url(url: str) -> str:
    """`https://hooks.slack.com/…` (webhook URLs embed secrets; members only see the host)."""
    parts = urlsplit(url or "")
    if not parts.scheme or not parts.netloc:
        return ""
    host = parts.netloc.rsplit("@", 1)[-1]
    return f"{parts.scheme}://{host}/…"


def masked_actions(actions: list[dict]) -> list[dict]:
    out = []
    for action in actions or []:
        action = dict(action)
        if action.get("type") in WEBHOOK_ACTIONS and action.get("url"):
            action["url"] = mask_url(action["url"])
        out.append(action)
    return out
