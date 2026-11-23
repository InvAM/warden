from datetime import UTC, datetime, timedelta

import pytest

from ingest.normalize import FILTERED, normalize_event, parse_timestamp

NOW = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)


def norm(raw, **kwargs):
    return normalize_event(raw, event_id="b" * 32, now=NOW, **kwargs)


def test_timestamps():
    assert parse_timestamp(1760000000.5, NOW) == datetime.fromtimestamp(1760000000.5, tz=UTC)
    assert parse_timestamp("2026-10-01T10:00:00Z", NOW) == datetime(2026, 10, 1, 10, tzinfo=UTC)
    assert parse_timestamp("2026-10-01T10:00:00", NOW) == datetime(2026, 10, 1, 10, tzinfo=UTC)
    assert parse_timestamp("2026-10-01T10:00:00-05:00", NOW) == datetime(2026, 10, 1, 15, tzinfo=UTC)
    assert parse_timestamp("garbage", NOW) == NOW
    assert parse_timestamp(None, NOW) == NOW
    assert parse_timestamp((NOW + timedelta(days=3)).timestamp(), NOW) == NOW  # future -> clamped


def test_defaults():
    event = norm({})
    assert event.level == "error"
    assert event.platform == "other"
    assert event.environment == "production"
    assert event.timestamp == NOW
    assert ["environment", "production"] in event.tags
    assert ["level", "error"] in event.tags


def test_levels():
    assert norm({"level": "WARN"}).level == "warning"
    assert norm({"level": "critical"}).level == "fatal"
    assert norm({"level": "nonsense"}).level == "error"


def test_tags_from_dict_and_list_plus_implicit():
    event = norm(
        {
            "tags": [["a", "1"], ["b", 2], "bad"],
            "release": "r1",
            "server_name": "web-1",
            "transaction": "/x",
            "contexts": {"browser": {"name": "Chrome"}, "os": {"name": "Linux"}, "runtime": {"name": "CPython"}},
        }
    )
    tags = dict(event.tags)
    assert tags["a"] == "1" and tags["b"] == "2"
    assert tags["release"] == "r1"
    assert tags["server_name"] == "web-1"
    assert tags["transaction"] == "/x"
    assert tags["browser"] == "Chrome" and tags["os"] == "Linux" and tags["runtime"] == "CPython"
    assert dict(norm({"tags": {"x": "y"}}).tags)["x"] == "y"


def test_browser_context_from_user_agent():
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0 Safari/537.36"
    event = norm({"request": {"headers": [["User-Agent", ua]]}})
    assert event.data["contexts"]["browser"]["name"] == "Chrome"
    assert event.data["contexts"]["os"]["name"] == "Windows"
    assert dict(event.tags)["browser"] == "Chrome"


def test_message_and_logentry():
    assert norm({"message": "hello"}).message == "hello"
    event = norm({"logentry": {"message": "Hi %s", "params": ["Ana"]}})
    assert event.message == "Hi Ana"
    assert event.data["logentry"]["message"] == "Hi %s"
    assert norm({"logentry": {"formatted": "done"}}).message == "done"


def test_breadcrumbs_list_or_values():
    crumbs = [{"timestamp": 1760000000, "category": "nav", "message": "go"}]
    assert norm({"breadcrumbs": crumbs}).data["breadcrumbs"][0]["category"] == "nav"
    data = norm({"breadcrumbs": {"values": crumbs}}).data["breadcrumbs"][0]
    assert data["timestamp"].endswith("Z")
    assert data["type"] == "default" and data["level"] == "info"


def test_user_key_priority_and_auto_ip():
    assert norm({"user": {"id": 7, "email": "a@b.c"}}).user_key == "id:7"
    assert norm({"user": {"email": "a@b.c"}}).user_key == "email:a@b.c"
    event = norm({"user": {"ip_address": "{{auto}}"}}, client_ip="1.2.3.4")
    assert event.data["user"]["ip_address"] == "1.2.3.4"
    assert event.user_key == "ip_address:1.2.3.4"
    assert norm({}).user_key == ""


def test_sensitive_data_is_scrubbed():
    event = norm(
        {
            "request": {
                "url": "https://x/login",
                "headers": {"Authorization": "Bearer abc", "Cookie": "s=1", "Accept": "json"},
                "cookies": {"sessionid": "x"},
                "data": {"password": "hunter2", "username": "ana"},
                "query_string": "token=abc&page=2",
            },
            "extra": {"api_key": "k", "author": "ana"},
            "exception": {
                "values": [
                    {"type": "E", "stacktrace": {"frames": [{"function": "f", "vars": {"secret": "s", "n": 1}}]}}
                ]
            },
        }
    )
    request = event.data["request"]
    assert request["headers"]["Authorization"] == FILTERED
    assert request["headers"]["Cookie"] == FILTERED
    assert request["headers"]["Accept"] == "json"
    assert request["cookies"] == FILTERED
    assert request["data"] == {"password": FILTERED, "username": "ana"}
    assert "abc" not in request["query_string"]
    assert event.data["extra"] == {"api_key": FILTERED, "author": "ana"}
    assert event.data["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"] == {"secret": FILTERED, "n": 1}


def test_nul_bytes_and_nan_are_cleaned():
    event = norm({"message": "a\x00b", "extra": {"v": float("nan"), "k\x00": 1}})
    assert event.message == "ab"
    assert event.data["extra"] == {"v": None, "k": 1}


@pytest.mark.parametrize(
    "frame",
    [
        {"filename": "https://browser.sentry-cdn.com/11.7.0/bundle.min.js", "function": "x", "in_app": True},
        {"abs_path": "/srv/app/node_modules/express/lib/router.js", "function": "handle", "in_app": True},
        {"filename": "app:///node_modules/@sentry/core/build/index.js", "in_app": True},
        {"filename": "chrome-extension://abc/content.js", "in_app": True},
        {"filename": "https://shop.pe/index.html", "function": "sentryWrapped", "in_app": True},
    ],
)
def test_vendor_and_sdk_frames_are_never_in_app(frame):
    from ingest.normalize import normalize_frame

    assert normalize_frame(frame)["in_app"] is False


def test_in_app_flag_is_kept_for_application_frames():
    from ingest.normalize import normalize_frame

    assert normalize_frame({"filename": "https://shop.pe/assets/app.js", "in_app": True})["in_app"] is True
    assert normalize_frame({"filename": "app/views.py"})["in_app"] is None
