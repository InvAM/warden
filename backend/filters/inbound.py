"""Inbound data filters (`register_event_filter`): run on the raw payload before normalization and before
the event counts against the rate limit. A filtered event is dropped (`DropEvent`) and counted in
`FilteredStat`; the SDK still gets 200.

Patterns follow Sentry's (Relay's) built-in filters closely.
"""

import ipaddress
import logging
import re
from functools import lru_cache
from urllib.parse import urlsplit

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.hooks import DropEvent, IngestContext

from .models import FilteredStat, FilterReason, InboundFilterConfig, LegacyBrowser

logger = logging.getLogger("warden.ingest")

# --- browser extensions -----------------------------------------------------------------------

EXTENSION_MESSAGES = re.compile(
    "|".join(
        [
            r"top\.GLOBALS",
            r"originalCreateNotification",
            r"canvas\.contentDocument",
            r"MyApp_RemoveAllHighlights",
            r"http://tt\.epicplay\.com",
            r"Can't find variable: ZiteReader",
            r"jigsaw is not defined",
            r"ComboSearch is not defined",
            r"http://loading\.retry\.widdit\.com/",
            r"atomicFindClose",
            r"fb_xd_fragment",
            r"bmi_SafeAddOnload",
            r"EBCallBackMessageReceived",
            r"_gCrWeb",
            r"conduitPage",
            r"null is not an object \(evaluating 'elt\.parentNode'\)",
            r"plugin\.setSuspendState is not a function",
            r"Extension context invalidated",
            r"webkit-masked-url:",
            r"can't access dead object",
            r"Cannot redefine property: (?:solana|ethereum|googletag)",
            r"undefined is not an object \(evaluating 'a\.L'\)",
            r"chrome-extension://",
            r"moz-extension://",
            r"safari(?:-web)?-extension://",
        ]
    ),
    re.IGNORECASE,
)
EXTENSION_SOURCES = re.compile(
    "|".join(
        [
            r"graph\.facebook\.com",
            r"connect\.facebook\.net",
            r"eatdifferent\.com\.woopra-ns\.com",
            r"static\.woopra\.com/js/woopra\.js",
            r"^chrome(?:-extension)?:",
            r"127\.0\.0\.1:4001/isrunning",
            r"webappstoolbarba\.texthelp\.com/",
            r"metrics\.itunes\.apple\.com\.edgesuite\.net/",
            r"kaspersky-labs\.com",
            r"2mdn\.net",
            r"^safari(?:-web)?-extension:",
            r"^moz-extension:",
            r"^ms-browser-extension:",
            r"^webkit-masked-url:",
        ]
    ),
    re.IGNORECASE,
)

# --- web crawlers -----------------------------------------------------------------------------

WEB_CRAWLERS = re.compile(
    "|".join(
        [
            r"Mediapartners-Google",
            r"AdsBot-Google",
            r"Googlebot",
            r"FeedFetcher-Google",
            r"Storebot-Google",
            r"Google-InspectionTool",
            r"BingBot",
            r"BingPreview",
            r"Baiduspider",
            r"Slurp",
            r"Sogou",
            r"facebookexternalhit",
            r"facebookcatalog",
            r"ia_archiver",
            r"bots?[/\s\);]",
            r"spider[/\s\);]",
            r"Slack",
            r"Calypso AppCrawler",
            r"pingdom",
            r"lyticsbot",
            r"AWS Security Scanner",
            r"HubSpot Crawler",
            r"Bytespider",
            r"Better Uptime",
            r"Cloudflare-Healthchecks",
            r"GTmetrix",
            r"BrightEdgeOnCrawl",
            r"ELB-HealthChecker",
            r"naver\.me/spd",
            r"yandex\.com/bots",
            r"YandexBot",
            r"ByteDance",
            r"Applebot",
            r"GPTBot",
            r"ClaudeBot",
            r"PetalBot",
            r"AhrefsBot",
            r"SemrushBot",
            r"DuckDuckBot",
            r"UptimeRobot",
        ]
    ),
    re.IGNORECASE,
)

# --- legacy browsers --------------------------------------------------------------------------

_MSIE = re.compile(r"MSIE (\d+)")
_TRIDENT = re.compile(r"Trident/\d+.*rv:(\d+)")
_EDGE_HTML = re.compile(r"Edge/(\d+)")
_OPERA_MINI = re.compile(r"Opera Mini/(\d+)")
_OPERA_PRESTO = re.compile(r"^Opera/\d+.*Version/(\d+)|^Opera/(\d+)|Opera (\d+)")
_SAFARI = re.compile(r"Version/(\d+)[.\d]* (?:Mobile/\S+ )?Safari/")
_ANDROID = re.compile(r"Android (\d+)")


def legacy_browser(user_agent: str) -> str | None:
    """The `LegacyBrowser` key matching the user agent, or None for a modern / unknown browser."""
    if not user_agent:
        return None
    match = _MSIE.search(user_agent)
    version = int(match.group(1)) if match else None
    if version is None:
        match = _TRIDENT.search(user_agent)
        version = int(match.group(1)) if match else None
    if version is not None:
        if version <= 8:
            return LegacyBrowser.IE_PRE_9
        return {9: LegacyBrowser.IE9, 10: LegacyBrowser.IE10, 11: LegacyBrowser.IE11}.get(version)
    if _EDGE_HTML.search(user_agent):
        return LegacyBrowser.EDGE_PRE_79
    match = _OPERA_MINI.search(user_agent)
    if match:
        return LegacyBrowser.OPERA_MINI_PRE_8 if int(match.group(1)) < 8 else None
    match = _OPERA_PRESTO.search(user_agent)
    if match and "OPR/" not in user_agent:
        version = int(next(g for g in match.groups() if g))
        return LegacyBrowser.OPERA_PRE_15 if version < 15 else None
    is_chromium = re.search(r"Chrome/|Chromium/|CriOS/|FxiOS/|EdgiOS/", user_agent)
    match = _ANDROID.search(user_agent)
    if match and not is_chromium:
        return LegacyBrowser.ANDROID_PRE_4 if int(match.group(1)) < 4 else None
    match = _SAFARI.search(user_agent)
    if match and not is_chromium:
        return LegacyBrowser.SAFARI_PRE_6 if int(match.group(1)) < 6 else None
    return None


# --- globs / ips ------------------------------------------------------------------------------


@lru_cache(maxsize=512)
def glob_regex(pattern: str) -> re.Pattern:
    """`*` = any text, `?` = one character; everything else literal; case-insensitive, whole string."""
    parts = []
    for char in pattern:
        if char == "*":
            parts.append(".*")
        elif char == "?":
            parts.append(".")
        else:
            parts.append(re.escape(char))
    return re.compile("".join(parts), re.IGNORECASE | re.DOTALL)


def glob_match(patterns: list[str], value: str) -> bool:
    return any(glob_regex(p).fullmatch(value) for p in patterns if p)


@lru_cache(maxsize=512)
def parse_network(value: str):
    return ipaddress.ip_network(value.strip(), strict=False)


def ip_blocked(ip: str | None, networks: list[str]) -> bool:
    if not ip or not networks:
        return False
    try:
        address = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    for value in networks:
        try:
            network = parse_network(value)
        except ValueError:
            continue
        if address.version == network.version and address in network:
            return True
    return False


# --- raw payload helpers ----------------------------------------------------------------------


def _exception_values(raw: dict) -> list[dict]:
    exc = raw.get("exception")
    if isinstance(exc, dict):
        exc = exc.get("values")
    return [v for v in exc if isinstance(v, dict)] if isinstance(exc, list) else []


def _frames(value: dict) -> list[dict]:
    stacktrace = value.get("stacktrace")
    frames = stacktrace.get("frames") if isinstance(stacktrace, dict) else None
    return [f for f in frames if isinstance(f, dict)] if isinstance(frames, list) else []


def _str(value) -> str:
    return value if isinstance(value, str) else ""


def event_messages(raw: dict) -> list[str]:
    """Texts error-message filters match against: `Type: value` per exception, and the message."""
    out = []
    for value in _exception_values(raw):
        exc_type, exc_value = _str(value.get("type")), _str(value.get("value"))
        if exc_type and exc_value:
            out.append(f"{exc_type}: {exc_value}")
        elif exc_type or exc_value:
            out.append(exc_type or exc_value)
    message = raw.get("message")
    if isinstance(message, dict):
        out += [_str(message.get("formatted")), _str(message.get("message"))]
    else:
        out.append(_str(message))
    logentry = raw.get("logentry")
    if isinstance(logentry, dict):
        out += [_str(logentry.get("formatted")), _str(logentry.get("message"))]
    return [m for m in out if m]


def _request_headers(raw: dict) -> dict[str, str]:
    request = raw.get("request")
    headers = request.get("headers") if isinstance(request, dict) else None
    pairs = []
    if isinstance(headers, dict):
        pairs = headers.items()
    elif isinstance(headers, list):
        pairs = [p for p in headers if isinstance(p, (list, tuple)) and len(p) == 2]
    return {str(k).lower(): _str(v) for k, v in pairs}


def event_user_agent(ctx: IngestContext, raw: dict) -> str:
    return _request_headers(raw).get("user-agent") or (ctx.user_agent if ctx is not None else "") or ""


def is_browser_extension(raw: dict) -> bool:
    for value in _exception_values(raw):
        text = f"{_str(value.get('type'))}: {_str(value.get('value'))}"
        if EXTENSION_MESSAGES.search(text):
            return True
        frames = _frames(value)
        if frames:
            top = frames[-1]  # newest frame (Sentry order: oldest -> newest)
            source = _str(top.get("abs_path")) or _str(top.get("filename"))
            if source and EXTENSION_SOURCES.search(source):
                return True
    return any(EXTENSION_MESSAGES.search(m) for m in event_messages(raw))


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0"}


def is_localhost(raw: dict) -> bool:
    server_name = _str(raw.get("server_name")).strip().lower()
    if server_name in LOCAL_HOSTS or server_name.endswith(".localhost"):
        return True
    request = raw.get("request")
    url = _str(request.get("url")) if isinstance(request, dict) else ""
    if url:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        if host in LOCAL_HOSTS or host.endswith(".localhost"):
            return True
    user = raw.get("user")
    ip = _str(user.get("ip_address")) if isinstance(user, dict) else ""
    return ip in ("127.0.0.1", "::1")


# --- the filter -------------------------------------------------------------------------------


def matching_reason(config: InboundFilterConfig, ctx: IngestContext, raw: dict) -> str | None:
    """First filter that discards the event, or None."""
    if config.blocked_ips and ip_blocked(ctx.client_ip if ctx is not None else None, config.blocked_ips):
        return FilterReason.IP_ADDRESSES
    if config.environments:
        environment = (_str(raw.get("environment")) or "production").strip().lower()
        if environment in {e.strip().lower() for e in config.environments}:
            return FilterReason.ENVIRONMENTS
    if config.releases and glob_match(config.releases, _str(raw.get("release")).strip()):
        return FilterReason.RELEASES
    if config.localhost and is_localhost(raw):
        return FilterReason.LOCALHOST
    if config.browser_extensions and is_browser_extension(raw):
        return FilterReason.BROWSER_EXTENSIONS
    if config.web_crawlers or config.legacy_browsers:
        user_agent = event_user_agent(ctx, raw)
        if config.web_crawlers and user_agent and WEB_CRAWLERS.search(user_agent):
            return FilterReason.WEB_CRAWLERS
        if config.legacy_browsers:
            browser = legacy_browser(user_agent)
            if browser and browser in (config.legacy_browser_list or []):
                return FilterReason.LEGACY_BROWSERS
    if config.error_messages and any(glob_match(config.error_messages, m) for m in event_messages(raw)):
        return FilterReason.ERROR_MESSAGES
    return None


def record_filtered(project_id: int, reason: str, count: int = 1) -> None:
    today = timezone.now().date()
    stats = FilteredStat.objects.filter(project_id=project_id, date=today, reason=reason)
    with transaction.atomic():
        if not stats.update(count=F("count") + count):
            try:
                with transaction.atomic():
                    FilteredStat.objects.create(project_id=project_id, date=today, reason=reason, count=count)
            except IntegrityError:
                stats.update(count=F("count") + count)


def inbound_filter(ctx: IngestContext, raw: dict) -> None:
    if ctx is None or not isinstance(raw, dict):
        return
    config = InboundFilterConfig.objects.filter(project_id=ctx.project.pk).first()
    if config is None:
        return
    reason = matching_reason(config, ctx, raw)
    if reason is None:
        return
    try:
        record_filtered(ctx.project.pk, reason)
    except Exception:
        logger.exception("could not record filtered event stats")
    raise DropEvent(reason)
