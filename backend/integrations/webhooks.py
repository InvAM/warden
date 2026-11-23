"""GitHub webhook receiver: keeps linked GitHub issues' state in sync (HMAC-SHA256 verified).

Configure it in the repository (or organization) settings on GitHub: payload URL
`{WARDEN_PUBLIC_URL}/api/integrations/github/webhook/<webhook id>`, content type `application/json`, the
secret shown when connecting, and the "Issues" event.
"""

import hashlib
import hmac
import json
import logging

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from ingest.body import read_body
from ingest.errors import IngestError

from .crypto import DecryptionError
from .models import ExternalIssue, Integration, Provider

logger = logging.getLogger("warden.integrations")

MAX_WEBHOOK_BODY = 5 * 1024 * 1024


def valid_signature(secret: str, body: bytes, header: str) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.strip().encode())


@csrf_exempt
def github_webhook_view(request, webhook_id):
    if request.method != "POST":
        response = JsonResponse({"detail": "Método no permitido."}, status=405)
        response["Allow"] = "POST"
        return response
    integration = Integration.objects.filter(webhook_id=webhook_id, provider=Provider.GITHUB).first()
    if integration is None:
        return JsonResponse({"detail": "No encontrado."}, status=404)
    try:
        body = read_body(request, MAX_WEBHOOK_BODY)
    except IngestError as exc:
        return JsonResponse({"detail": exc.detail}, status=exc.status)
    try:
        secret = integration.webhook_secret
    except DecryptionError:
        secret = ""
    if not valid_signature(secret, body, request.headers.get("X-Hub-Signature-256", "")):
        return JsonResponse({"detail": "Firma inválida."}, status=401)

    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return JsonResponse({"ok": True})
    if event != "issues":
        return JsonResponse({"ignored": event or "unknown"}, status=202)
    try:
        payload = json.loads(body)
        repo = payload["repository"]["full_name"]
        issue = payload["issue"]
        number = str(int(issue["number"]))
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"detail": "Payload inválido."}, status=400)
    state = str(issue.get("state") or "")[:100]
    updates = {"status": state, "closed": state == "closed", "status_checked_at": timezone.now()}
    if isinstance(issue.get("title"), str):
        updates["title"] = issue["title"][:500]
    updated = ExternalIssue.objects.filter(
        integration=integration, provider=Provider.GITHUB, repo__iexact=repo, external_id=number
    ).update(**updates)
    logger.info("github webhook %s %s#%s -> %s link(s)", payload.get("action"), repo, number, updated)
    return JsonResponse({"updated": updated})
