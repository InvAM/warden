"""Single-page-app fallback: serves `frontend/dist/index.html` for client-side routes.

Real files in `frontend/dist` (e.g. /assets/*.js, /favicon.svg) are served by WhiteNoise before
this view is reached.
"""

import base64
import hashlib
import re
import threading

from django.conf import settings
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseNotFound

_INLINE_SCRIPT_RE = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_lock = threading.Lock()
_cache: dict = {}

NOT_BUILT_HTML = """<!doctype html>
<html lang="es">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Warden</title>
<style>body{font-family:system-ui,sans-serif;background:#FAFAFA;color:#111;display:grid;place-items:center;
min-height:100vh;margin:0}main{max-width:32rem;padding:2rem}code{background:#F2F2F2;padding:.1rem .3rem;
border-radius:4px}h1{color:#007A45}</style></head>
<body><main><h1>Warden</h1>
<p>El frontend no está compilado. Ejecuta <code>npm run build</code> en <code>frontend/</code>
(o usa el servidor de desarrollo de Vite en el puerto 5173).</p>
<p>La API está disponible en <code>/api/</code>.</p></main></body>
</html>
"""


def _content_security_policy(html: str) -> str:
    hashes = [
        "'sha256-" + base64.b64encode(hashlib.sha256(m.group(1).encode("utf-8")).digest()).decode() + "'"
        for m in _INLINE_SCRIPT_RE.finditer(html)
        if m.group(1).strip()
    ]
    directives = [
        "default-src 'self'",
        " ".join(["script-src 'self' https://accounts.google.com/gsi/client", *hashes]),
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://accounts.google.com/gsi/style",
        "font-src 'self' https://fonts.gstatic.com data:",
        "img-src 'self' data: blob: https:",
        "connect-src 'self' https://accounts.google.com/gsi/",
        "frame-src https://accounts.google.com/gsi/",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "object-src 'none'",
    ]
    return "; ".join(directives)


def _load_index() -> tuple[str, str] | None:
    index = settings.FRONTEND_DIST / "index.html"
    try:
        mtime = index.stat().st_mtime_ns
    except OSError:
        return None
    with _lock:
        if _cache.get("path") != index or _cache.get("mtime") != mtime:
            html = index.read_text(encoding="utf-8")
            _cache.update(path=index, mtime=mtime, html=html, csp=_content_security_policy(html))
        return _cache["html"], _cache["csp"]


def spa_view(request, path: str = ""):
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    if path.startswith(("assets/", "static/")):
        return HttpResponseNotFound("Not found", content_type="text/plain")
    loaded = _load_index()
    if loaded is None:
        html, csp = NOT_BUILT_HTML, _content_security_policy("")
    else:
        html, csp = loaded
    response = HttpResponse(html, content_type="text/html; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    if settings.WARDEN_CSP:
        response["Content-Security-Policy"] = csp
    return response
