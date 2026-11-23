"""Glue between models and provider clients: building clients from stored (encrypted) credentials,
connecting integrations, creating/linking external issues and refreshing their cached status."""

import logging
import os
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import exceptions, status

from .clients import GitHubClient, JiraClient, ProviderError
from .crypto import DecryptionError
from .models import ExternalIssue, Integration, Provider

logger = logging.getLogger("warden.integrations")

STATUS_TTL = timedelta(minutes=5)
MAX_REFRESH = 10


class UpstreamError(exceptions.APIException):
    status_code = status.HTTP_502_BAD_GATEWAY
    default_detail = "El servicio externo respondió con un error."


def api_error(exc: ProviderError) -> exceptions.APIException:
    """Map a provider failure to an API error: validation problems -> 400, the rest -> 502."""
    if exc.status in (400, 422):
        return exceptions.ValidationError({"detail": [exc.detail]})
    if exc.status == 404:
        return exceptions.ValidationError({"detail": [exc.detail]})
    return UpstreamError(exc.detail)


def jira_allow_any_host() -> bool:
    value = getattr(settings, "WARDEN_JIRA_ALLOW_ANY_HOST", None)
    if value is None:
        value = os.environ.get("WARDEN_JIRA_ALLOW_ANY_HOST", "").strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def get_integration(organization, provider: str) -> Integration:
    integration = Integration.objects.filter(organization=organization, provider=provider).first()
    if integration is None:
        name = Provider(provider).label
        raise exceptions.ValidationError({"detail": [f"{name} no está conectado en esta organización."]})
    return integration


def github_client(integration: Integration) -> GitHubClient:
    try:
        token = integration.secret
    except DecryptionError as exc:
        raise UpstreamError(str(exc)) from None
    return GitHubClient(token, auth=(integration.config or {}).get("auth", "pat"))


def jira_client(integration: Integration) -> JiraClient:
    config = integration.config or {}
    try:
        token = integration.secret
    except DecryptionError as exc:
        raise UpstreamError(str(exc)) from None
    return JiraClient(config.get("siteUrl", ""), config.get("email", ""), token)


def mark(integration: Integration, error: ProviderError | None) -> None:
    """Remember the last outcome so the settings page can flag broken credentials."""
    new_status = "error" if error is not None and error.status in (0, 401, 403) else "active"
    new_error = error.detail[:500] if error is not None and new_status == "error" else ""
    if (integration.status, integration.last_error) != (new_status, new_error):
        integration.status, integration.last_error = new_status, new_error
        integration.save(update_fields=["status", "last_error", "updated_at"])


def call(integration: Integration, fn, *args, **kwargs):
    """Run a client call, record the integration health and translate errors for the API."""
    try:
        result = fn(*args, **kwargs)
    except ProviderError as exc:
        mark(integration, exc)
        raise api_error(exc) from None
    mark(integration, None)
    return result


def fetch_external(integration: Integration, link: ExternalIssue) -> dict:
    if link.provider == Provider.GITHUB:
        return github_client(integration).get_issue(link.repo, link.external_id)
    return jira_client(integration).get_issue(link.key)


def apply_info(link: ExternalIssue, info: dict) -> None:
    link.title = (info.get("title") or link.title)[:500]
    link.status = (info.get("status") or "")[:100]
    link.closed = bool(info.get("closed"))
    if info.get("url"):
        link.url = info["url"][:500]
    link.status_checked_at = timezone.now()


def refresh_stale(links: list[ExternalIssue]) -> None:
    """Refresh the status of links not checked in STATUS_TTL (cached; failures keep the old status)."""
    now = timezone.now()
    stale = [
        link
        for link in links
        if link.integration_id and (link.status_checked_at is None or now - link.status_checked_at > STATUS_TTL)
    ][:MAX_REFRESH]
    for link in stale:
        try:
            info = fetch_external(link.integration, link)
        except (ProviderError, exceptions.APIException) as exc:
            logger.info("could not refresh %s: %s", link.key, getattr(exc, "detail", exc))
            link.status_checked_at = now  # do not retry on every page view
            link.save(update_fields=["status_checked_at"])
            continue
        apply_info(link, info)
        link.save(update_fields=["title", "status", "closed", "url", "status_checked_at"])
