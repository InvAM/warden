"""Serves the Warden agent (`agent/` at the repo root) so servers can install it without cloning the repo.

`GET /agent/warden_agent.py`, `/agent/warden-agent.example.toml`, `/agent/warden-agent.service`, `/agent/README.md`
(plain text) and `/agent/version` (JSON). Public on purpose: it is code and examples, no secrets. Headers:
`X-Warden-Agent-Version` and `X-Warden-Agent-Sha256` (of the agent script) so an install can be verified.
"""

import hashlib
import re
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_safe

FILES = {
    "warden_agent.py": "text/plain; charset=utf-8",
    "warden-agent.example.toml": "text/plain; charset=utf-8",
    "warden-agent.service": "text/plain; charset=utf-8",
    "README.md": "text/markdown; charset=utf-8",
}
_VERSION = re.compile(rb'^__version__ = "([^"]+)"', re.MULTILINE)


def agent_dir() -> Path:
    return Path(getattr(settings, "WARDEN_AGENT_DIR", None) or settings.BASE_DIR.parent / "agent")


def _read(name: str) -> bytes | None:
    try:
        return (agent_dir() / name).read_bytes()
    except OSError:
        return None


def agent_info() -> dict:
    """{version, sha256} of the agent script; nulls when it is not deployed next to the backend."""
    script = _read("warden_agent.py")
    if script is None:
        return {"version": None, "sha256": None}
    match = _VERSION.search(script)
    return {"version": match.group(1).decode() if match else None, "sha256": hashlib.sha256(script).hexdigest()}


def _headers(response, info: dict):
    if info["version"]:
        response["X-Warden-Agent-Version"] = info["version"]
        response["X-Warden-Agent-Sha256"] = info["sha256"]
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_safe
def agent_file_view(request, name: str):
    info = agent_info()
    if name == "version":
        if info["version"] is None:
            return JsonResponse({"detail": "El agente no está disponible en este servidor."}, status=404)
        return _headers(JsonResponse(info), info)
    if name not in FILES:
        return JsonResponse({"detail": "Archivo del agente no encontrado."}, status=404)
    content = _read(name)
    if content is None:
        return JsonResponse({"detail": "El agente no está disponible en este servidor."}, status=404)
    response = HttpResponse(content, content_type=FILES[name])
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return _headers(response, info)
