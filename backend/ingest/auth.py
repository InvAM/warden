"""Client key (DSN public key) extraction and validation for ingestion endpoints."""

import re
from urllib.parse import urlsplit

from orgs.models import Project, ProjectKey

from .errors import NotFound, Unauthorized

_KEY_RE = re.compile(r"^[0-9a-f]{32}$")


def parse_auth_header(value: str) -> dict[str, str]:
    """Parse `Sentry sentry_key=..., sentry_version=7, sentry_client=...`."""
    value = (value or "").strip()
    if value[:7].lower() == "sentry ":
        value = value[7:]
    result: dict[str, str] = {}
    for part in value.split(","):
        key, sep, val = part.strip().partition("=")
        if sep:
            result[key.strip().lower()] = val.strip()
    return result


def key_from_request(request) -> str | None:
    for header in ("X-Sentry-Auth", "Authorization"):
        raw = request.headers.get(header)
        if raw and (header == "X-Sentry-Auth" or raw.lower().startswith("sentry ")):
            key = parse_auth_header(raw).get("sentry_key")
            if key:
                return key
    return request.GET.get("sentry_key") or None


def key_from_dsn(dsn) -> str | None:
    if not isinstance(dsn, str) or not dsn:
        return None
    try:
        return urlsplit(dsn).username or None
    except ValueError:
        return None


def authenticate(project_id: int, public_key: str | None) -> ProjectKey:
    """Return the active key for `project_id` or raise NotFound (unknown project) / Unauthorized."""
    key = None
    if public_key and _KEY_RE.match(public_key.lower()):
        key = (
            ProjectKey.objects.select_related("project", "project__organization")
            .filter(public_key=public_key.lower())
            .first()
        )
    if key is not None and key.project_id == project_id:
        if not key.active:
            raise Unauthorized("La clave del DSN está desactivada.")
        return key
    if not Project.objects.filter(pk=project_id).exists():
        raise NotFound("Proyecto no encontrado.")
    if not public_key:
        raise Unauthorized("Falta la clave pública (sentry_key).")
    raise Unauthorized("Clave pública inválida para este proyecto.")
