"""Alerting feature: inbound data filters (filters app)."""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from filters.inbound import glob_match, ip_blocked, legacy_browser
from filters.models import FilteredStat, InboundFilterConfig, LegacyBrowser
from filters.services import cleanup_stats
from issues.models import Event
from orgs.models import RateLimitWindow

from .conftest import exception_event, make_envelope

UA_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


@pytest.fixture
def config(project):
    return InboundFilterConfig.objects.create(project=project, legacy_browser_list=list(LegacyBrowser.values))


@pytest.fixture
def post(ingest):
    def _post(event, **headers):
        response = ingest(make_envelope([event]), **headers)
        assert response.status_code == 200, response.content
        return response

    return _post


def stored(project) -> int:
    return Event.objects.filter(project=project).count()


def stats(project) -> dict:
    return dict(FilteredStat.objects.filter(project=project).values_list("reason", "count"))


def browser_event(user_agent=UA_CHROME, **extra):
    return exception_event(
        "TypeError",
        "x is undefined",
        platform="javascript",
        request={"url": "https://app.pattern.pe/home", "headers": {"User-Agent": user_agent}},
        **extra,
    )


def test_no_config_keeps_everything(post, project):
    post(exception_event(server_name="localhost"))
    assert stored(project) == 1
    assert not FilteredStat.objects.exists()


def test_disabled_toggles_keep_everything(post, project, config):
    post(exception_event(server_name="localhost"))
    post(browser_event("Googlebot/2.1 (+http://www.google.com/bot.html)"))
    assert stored(project) == 2


@pytest.mark.parametrize(
    "event",
    [
        exception_event("TypeError", "top.GLOBALS is undefined", frames=[]),
        exception_event("Error", "Extension context invalidated.", frames=[]),
        exception_event("TypeError", "can't access dead object", frames=[]),
        exception_event(
            "TypeError",
            "x",
            frames=[{"abs_path": "chrome-extension://abcdef/content.js", "function": "f", "filename": "content.js"}],
        ),
        exception_event("TypeError", "x", frames=[{"abs_path": "moz-extension://1234/inject.js", "function": "f"}]),
        exception_event("TypeError", "x", frames=[{"abs_path": "safari-web-extension://1234/a.js", "function": "f"}]),
        exception_event("TypeError", "x", frames=[{"filename": "safari-extension://com.x/a.js", "function": "f"}]),
        exception_event("Error", "Cannot redefine property: ethereum", frames=[]),
    ],
)
def test_browser_extensions(post, project, config, event):
    config.browser_extensions = True
    config.save()
    post(event)
    assert stored(project) == 0
    assert stats(project) == {"browser_extensions": 1}


def test_browser_extensions_keeps_app_errors(post, project, config):
    config.browser_extensions = True
    config.save()
    post(
        exception_event(
            "TypeError", "x", frames=[{"abs_path": "https://app.pattern.pe/main.js", "function": "f", "in_app": True}]
        )
    )
    assert stored(project) == 1


@pytest.mark.parametrize(
    ("extra", "filtered"),
    [
        ({"server_name": "localhost"}, True),
        ({"server_name": "127.0.0.1"}, True),
        ({"server_name": "::1"}, True),
        ({"request": {"url": "http://localhost:3000/checkout"}}, True),
        ({"request": {"url": "http://127.0.0.1:8000/"}}, True),
        ({"request": {"url": "http://[::1]:8000/"}}, True),
        ({"user": {"ip_address": "127.0.0.1"}}, True),
        ({"server_name": "web-1"}, False),
        ({"request": {"url": "https://app.pattern.pe/"}}, False),
    ],
)
def test_localhost(post, project, config, extra, filtered):
    config.localhost = True
    config.save()
    post(exception_event(**extra))
    assert stored(project) == (0 if filtered else 1)
    assert stats(project) == ({"localhost": 1} if filtered else {})


@pytest.mark.parametrize(
    ("user_agent", "filtered"),
    [
        ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", True),
        ("Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", True),
        ("Mozilla/5.0 (compatible; YandexBot/3.0; +http://yandex.com/bots)", True),
        (
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.1; +https://openai.com/gptbot)",
            True,
        ),
        ("Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)", True),
        ("facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)", True),
        ("Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)", True),
        (UA_CHROME, False),
    ],
)
def test_web_crawlers(post, project, config, user_agent, filtered):
    config.web_crawlers = True
    config.save()
    post(browser_event(user_agent))
    assert stored(project) == (0 if filtered else 1)


def test_web_crawlers_uses_request_user_agent_as_fallback(post, project, config):
    config.web_crawlers = True
    config.save()
    post(exception_event(platform="javascript"), HTTP_USER_AGENT="Mozilla/5.0 (compatible; Baiduspider/2.0)")
    assert stats(project) == {"web_crawlers": 1}


LEGACY = [
    ("Mozilla/4.0 (compatible; MSIE 7.0; Windows NT 6.0)", LegacyBrowser.IE_PRE_9),
    ("Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; Trident/5.0)", LegacyBrowser.IE9),
    ("Mozilla/5.0 (compatible; MSIE 10.0; Windows NT 6.2; Trident/6.0)", LegacyBrowser.IE10),
    ("Mozilla/5.0 (Windows NT 10.0; WOW64; Trident/7.0; rv:11.0) like Gecko", LegacyBrowser.IE11),
    (
        "Mozilla/5.0 (Macintosh; U; Intel Mac OS X 10_6_8; en-us) AppleWebKit/534.50 (KHTML, like Gecko) "
        "Version/5.1 Safari/534.50",
        LegacyBrowser.SAFARI_PRE_6,
    ),
    ("Opera/9.80 (Windows NT 6.1; U; es-ES) Presto/2.9.181 Version/12.00", LegacyBrowser.OPERA_PRE_15),
    ("Opera/9.80 (J2ME/MIDP; Opera Mini/5.0.18741/18.794; U; en) Presto/2.4.15", LegacyBrowser.OPERA_MINI_PRE_8),
    (
        "Mozilla/5.0 (Linux; U; Android 2.3.6; en-us; GT-S5830) AppleWebKit/533.1 (KHTML, like Gecko) "
        "Version/4.0 Mobile Safari/533.1",
        LegacyBrowser.ANDROID_PRE_4,
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/70.0.3538.102 "
        "Safari/537.36 Edge/18.18363",
        LegacyBrowser.EDGE_PRE_79,
    ),
    (UA_CHROME, None),
    (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.0 Mobile/15E148 Safari/604.1",
        None,
    ),
    (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 "
        "Mobile Safari/537.36",
        None,
    ),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gecko/20100101 Firefox/131.0", None),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 "
        "Safari/537.36 OPR/115.0.0.0",
        None,
    ),
    ("", None),
]


@pytest.mark.parametrize(("user_agent", "expected"), LEGACY)
def test_legacy_browser_detection(user_agent, expected):
    assert legacy_browser(user_agent) == expected


def test_legacy_browsers_configurable_subset(post, project, config):
    config.legacy_browsers = True
    config.legacy_browser_list = [LegacyBrowser.IE_PRE_9, LegacyBrowser.IE9]
    config.save()
    post(browser_event("Mozilla/4.0 (compatible; MSIE 7.0; Windows NT 6.0)"))
    post(browser_event("Mozilla/5.0 (Windows NT 10.0; WOW64; Trident/7.0; rv:11.0) like Gecko"))  # IE11 not chosen
    post(browser_event())
    assert stored(project) == 2
    assert stats(project) == {"legacy_browsers": 1}


def test_error_message_globs(post, project, config):
    config.error_messages = ["*ResizeObserver loop*", "TypeError: Failed to fetch", "[object Object]"]
    config.save()
    post(exception_event("Error", "ResizeObserver loop limit exceeded", frames=[]))
    post(exception_event("TypeError", "failed to fetch", frames=[]))  # case-insensitive
    post({"message": "[object Object]"})  # brackets are literal, not a character class
    post({"logentry": {"message": "Uncaught ResizeObserver loop error"}})
    post(exception_event("TypeError", "Failed to fetch dynamically imported module", frames=[]))  # whole-string
    assert stored(project) == 1
    assert stats(project) == {"error_messages": 4}


def test_release_globs(post, project, config):
    config.releases = ["*-beta*", "web@1.0.?"]
    config.save()
    post(exception_event(release="web@2.0.0-beta.1"))
    post(exception_event(release="web@1.0.3"))
    post(exception_event(release="web@1.0.10"))
    post(exception_event())
    assert stored(project) == 2
    assert stats(project) == {"releases": 2}


def test_environments(post, project, config):
    config.environments = ["Development", "production"]
    config.save()
    post(exception_event(environment="development"))
    post(exception_event())  # default environment is production
    post(exception_event(environment="staging"))
    assert stored(project) == 1
    assert stats(project) == {"environments": 2}


def test_ip_blocklist(post, project, config, settings):
    config.blocked_ips = ["10.0.0.0/8", "2001:db8::1"]
    config.save()
    post(exception_event(), REMOTE_ADDR="10.1.2.3")
    post(exception_event(), REMOTE_ADDR="2001:db8::1")
    post(exception_event(), REMOTE_ADDR="192.168.1.1")
    assert stored(project) == 1
    assert stats(project) == {"ip_addresses": 2}


def test_filtered_events_do_not_count_against_rate_limit(post, project, config):
    config.environments = ["development"]
    config.save()
    project.rate_limit_per_minute = 1
    project.save()
    for _ in range(3):
        post(exception_event(environment="development"))
    assert not RateLimitWindow.objects.exists()
    post(exception_event())
    assert stored(project) == 1
    assert stats(project) == {"environments": 3}


def test_store_endpoint_is_filtered(ingest, project, config):
    import json

    config.localhost = True
    config.save()
    response = ingest(json.dumps(exception_event(server_name="localhost")).encode(), endpoint="store")
    assert response.status_code == 200 and response.json()["id"]
    assert stored(project) == 0


def test_glob_and_ip_helpers():
    assert glob_match(["a*c"], "ABC")
    assert not glob_match(["a?c"], "abbc")
    assert not glob_match([""], "")
    assert ip_blocked("192.168.0.7", ["192.168.0.0/24"])
    assert not ip_blocked("192.168.1.7", ["192.168.0.0/24"])
    assert not ip_blocked("not-an-ip", ["0.0.0.0/0"])
    assert not ip_blocked("::1", ["0.0.0.0/0"])
    assert not ip_blocked("1.2.3.4", ["garbage"])


def test_stats_retention(project):
    today = timezone.now().date()
    FilteredStat.objects.create(project=project, date=today - timedelta(days=91), reason="localhost", count=3)
    FilteredStat.objects.create(project=project, date=today, reason="localhost", count=1)
    assert cleanup_stats() == 1
    assert list(FilteredStat.objects.values_list("count", flat=True)) == [1]


# --- API --------------------------------------------------------------------------------------


def url(org, project, suffix=""):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/inbound-filters{suffix}"


def test_api_defaults(api, member, org, project):
    data = api(member).get(url(org, project)).json()
    assert data["browserExtensions"] is False and data["localhost"] is False
    assert data["legacyBrowserList"] == list(LegacyBrowser.values)
    assert data["updatedAt"] is None
    assert {c["id"] for c in data["legacyBrowserChoices"]} == set(LegacyBrowser.values)
    assert not InboundFilterConfig.objects.exists()


def test_api_update_and_validation(api, admin_user, member, org, project):
    client = api(admin_user)
    body = {
        "browserExtensions": True,
        "localhost": True,
        "webCrawlers": True,
        "legacyBrowsers": True,
        "legacyBrowserList": ["ie11", "ie9", "ie9"],
        "errorMessages": [" *ResizeObserver* ", "", "*ResizeObserver*"],
        "releases": ["*-beta"],
        "environments": ["development"],
        "blockedIps": ["10.0.0.0/8", "192.168.1.5", "192.168.1.5/32", "2001:db8::/32"],
    }
    response = client.put(url(org, project), body, format="json")
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["legacyBrowserList"] == ["ie9", "ie11"]
    assert data["errorMessages"] == ["*ResizeObserver*"]
    assert data["blockedIps"] == ["10.0.0.0/8", "192.168.1.5", "2001:db8::/32"]
    assert data["updatedAt"]
    assert api(member).get(url(org, project)).json()["blockedIps"] == data["blockedIps"]

    # Partial update keeps the rest.
    data = client.patch(url(org, project), {"localhost": False}, format="json").json()
    assert data["localhost"] is False and data["browserExtensions"] is True

    for bad in (
        {"blockedIps": ["999.1.1.1"]},
        {"legacyBrowserList": ["netscape"]},
        {"errorMessages": ["x" * 201]},
        {"environments": [f"e{i}" for i in range(101)]},
        {"localhost": "maybe"},
    ):
        response = client.put(url(org, project), bad, format="json")
        assert response.status_code == 400, bad
        assert isinstance(response.json()["detail"], str)


def test_api_stats(api, member, org, project):
    today = timezone.now().date()
    FilteredStat.objects.create(project=project, date=today, reason="localhost", count=3)
    FilteredStat.objects.create(project=project, date=today, reason="web_crawlers", count=2)
    FilteredStat.objects.create(project=project, date=today - timedelta(days=2), reason="localhost", count=4)
    FilteredStat.objects.create(project=project, date=today - timedelta(days=40), reason="localhost", count=100)
    data = api(member).get(url(org, project, "/stats")).json()
    assert data["days"] == 30 and data["total"] == 9
    assert data["byReason"]["localhost"] == 7 and data["byReason"]["web_crawlers"] == 2
    assert data["byReason"]["browser_extensions"] == 0
    assert len(data["series"]) == 30
    assert data["series"][-1] == {"date": today.isoformat(), "count": 5}
    assert data["series"][-3]["count"] == 4
    assert date.fromisoformat(data["series"][0]["date"]) == today - timedelta(days=29)
    data = api(member).get(url(org, project, "/stats?days=7")).json()
    assert len(data["series"]) == 7 and data["total"] == 9


@pytest.mark.parametrize(
    ("role", "method", "suffix", "expected"),
    [
        ("anonymous", "get", "", 401),
        ("outsider", "get", "", 404),
        ("member", "get", "", 200),
        ("member", "get", "/stats", 200),
        ("outsider", "get", "/stats", 404),
        ("member", "put", "", 403),
        ("admin", "put", "", 200),
        ("owner", "put", "", 200),
    ],
)
def test_api_permissions(api, org, project, owner, admin_user, member, outsider, role, method, suffix, expected):
    user = {"owner": owner, "admin": admin_user, "member": member, "outsider": outsider}.get(role)
    response = getattr(api(user), method)(url(org, project, suffix), {"localhost": True}, format="json")
    assert response.status_code == expected
