"""Alerting feature: issue alert rule evaluation (conditions, filters, match modes, intervals)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from alerts import rules as rules_module
from alerts.models import AlertRule, Notification, RuleFireHistory
from alerts.schema import SchemaError, normalize_actions, normalize_conditions, normalize_filters
from ingest.processing import process_event
from issues.models import Issue, IssueStatus

from .conftest import exception_event

EMAIL_ALL = [{"type": "email", "target": "all_members"}]


@pytest.fixture
def no_default_rules(project):
    project.alert_rules.all().delete()
    return project


@pytest.fixture
def make_rule(project, no_default_rules):
    def _make(conditions, filters=(), match="any", filter_match="all", frequency=0, actions=None, **extra):
        return AlertRule.objects.create(
            project=project,
            name=extra.pop("name", "Regla"),
            conditions=list(conditions),
            filters=list(filters),
            match=match,
            filter_match=filter_match,
            frequency=frequency,
            actions=EMAIL_ALL if actions is None else actions,
            **extra,
        )

    return _make


@pytest.fixture
def store(project, django_capture_on_commit_callbacks):
    """Store an event and run the event-stored hooks; returns the fires created by it."""

    def _store(event=None, **kwargs):
        before = set(RuleFireHistory.objects.values_list("id", flat=True))
        with django_capture_on_commit_callbacks(execute=True):
            process_event(project, event or exception_event(**kwargs))
        return list(RuleFireHistory.objects.exclude(id__in=before).order_by("id"))

    return _store


def ago(**kwargs) -> float:
    return (timezone.now() - timedelta(**kwargs)).timestamp()


# --- conditions -------------------------------------------------------------------------------


def test_first_seen(make_rule, store):
    rule = make_rule([{"type": "first_seen"}])
    fires = store()
    assert [f.rule_id for f in fires] == [rule.pk]
    assert fires[0].reasons == ["first_seen"]
    assert store() == []  # existing issue
    rule.refresh_from_db()
    assert rule.last_fired_at is not None
    notification = Notification.objects.get()
    assert notification.kind == "issue_alert" and notification.rule == rule
    assert notification.actions == EMAIL_ALL
    assert notification.payload["reasons"] == ["first_seen"]
    assert fires[0].notification == notification


def test_regression(make_rule, store):
    make_rule([{"type": "regression"}])
    assert store() == []
    Issue.objects.update(status=IssueStatus.RESOLVED)
    fires = store()
    assert [f.reasons for f in fires] == [["regression"]]
    assert store() == []  # unresolved again: no longer a regression


def test_reappeared_fires_for_ignored_issues_only(make_rule, store):
    make_rule([{"type": "reappeared"}])
    assert store() == []
    Issue.objects.update(status=IssueStatus.IGNORED)
    assert [f.reasons for f in store()] == [["reappeared"]]


def test_ignored_issue_does_not_fire_other_conditions(make_rule, store):
    make_rule([{"type": "event_frequency", "value": 0, "interval": "1h"}])
    assert len(store()) == 1  # frequency > 0 on the first event
    Issue.objects.update(status=IssueStatus.IGNORED)
    assert store() == []


def test_event_frequency_window(make_rule, store):
    make_rule([{"type": "event_frequency", "value": 3, "interval": "1h"}])
    # Old events (outside the 1 h window) do not count.
    for _ in range(3):
        assert store(timestamp=ago(hours=2)) == []
    assert store() == []  # 1 in window
    assert store() == []  # 2
    assert store() == []  # 3: not > 3
    fires = store()  # 4 > 3
    assert [f.reasons for f in fires] == [["event_frequency"]]


@pytest.mark.parametrize(
    ("interval", "inside", "outside"), [("1m", 30, 90), ("5m", 200, 400), ("1d", 3600 * 20, 3600 * 30)]
)
def test_event_frequency_intervals(make_rule, store, interval, inside, outside):
    make_rule([{"type": "event_frequency", "value": 1, "interval": interval}])
    assert store(timestamp=ago(seconds=outside)) == []
    assert store(timestamp=ago(seconds=outside)) == []
    assert store(timestamp=ago(seconds=inside)) == []
    assert len(store()) == 1


def test_event_unique_users(make_rule, store):
    make_rule([{"type": "event_unique_users", "value": 2, "interval": "1h"}])
    assert store(user={"id": "a"}) == []
    assert store(user={"id": "a"}) == []
    assert store(user={"id": "b"}) == []
    assert store() == []  # no user
    assert store(user={"id": "c"}, timestamp=ago(hours=3)) == []  # outside the window
    assert [f.reasons for f in store(user={"id": "d"})] == [["event_unique_users"]]


def test_frequency_count_is_bounded(make_rule, store, monkeypatch):
    calls = []
    original = rules_module.count_events

    def spy(issue, since, until, limit):
        calls.append(limit)
        return original(issue, since, until, limit)

    monkeypatch.setattr(rules_module, "count_events", spy)
    make_rule([{"type": "event_frequency", "value": 2, "interval": "1h"}])
    store()
    store()
    assert calls == []  # times_seen <= threshold: no query at all
    store()
    assert calls == [3]  # at most threshold + 1 rows


def test_match_any_and_all(make_rule, store):
    any_rule = make_rule([{"type": "first_seen"}, {"type": "regression"}], match="any", name="any")
    all_rule = make_rule(
        [{"type": "first_seen"}, {"type": "event_frequency", "value": 0, "interval": "1h"}], match="all", name="all"
    )
    impossible = make_rule([{"type": "first_seen"}, {"type": "regression"}], match="all", name="never")
    fires = store()
    assert {f.rule_id for f in fires} == {any_rule.pk, all_rule.pk}
    assert impossible.pk not in {f.rule_id for f in fires}
    by_rule = {f.rule_id: f.reasons for f in fires}
    assert by_rule[all_rule.pk] == ["first_seen", "event_frequency"]
    assert by_rule[any_rule.pk] == ["first_seen"]


def test_match_all_with_frequency_failing(make_rule, store):
    make_rule([{"type": "first_seen"}, {"type": "event_frequency", "value": 5, "interval": "1h"}], match="all")
    assert store() == []


def test_disabled_rule_does_not_fire(make_rule, store):
    make_rule([{"type": "first_seen"}], enabled=False)
    assert store() == []


def test_rule_without_actions_records_history_only(make_rule, store):
    make_rule([{"type": "first_seen"}], actions=[])
    fires = store()
    assert len(fires) == 1 and fires[0].notification is None
    assert not Notification.objects.exists()


# --- action interval --------------------------------------------------------------------------


def test_action_interval_per_issue(make_rule, store):
    make_rule([{"type": "event_frequency", "value": 0, "interval": "1h"}], frequency=30)
    assert len(store()) == 1
    assert store() == []  # same issue within 30 min
    other = store(exception_event("TypeError", "other", frames=[]))
    assert len(other) == 1  # another issue is not throttled
    RuleFireHistory.objects.update(fired_at=timezone.now() - timedelta(minutes=31))
    assert len(store()) == 1


def test_zero_interval_fires_every_time(make_rule, store):
    make_rule([{"type": "event_frequency", "value": 0, "interval": "1h"}], frequency=0)
    assert len(store()) == 1
    assert len(store()) == 1


def test_fire_rule_rechecks_interval(make_rule, project):
    rule = make_rule([{"type": "first_seen"}], frequency=60)
    result = process_event(project, exception_event())
    from ingest.hooks import StoredEvent
    from issues.models import Event

    event = Event.objects.get(event_id=result.event_id)
    stored = StoredEvent(event, event.issue, "new")
    now = timezone.now()
    assert rules_module.fire_rule(rule, stored, ["first_seen"], now) is not None
    # A concurrent evaluation that passed the first check is stopped by the locked re-check.
    assert rules_module.fire_rule(rule, stored, ["first_seen"], now) is None
    assert RuleFireHistory.objects.count() == 1


def test_errors_in_one_rule_do_not_stop_others(make_rule, store, monkeypatch):
    bad = make_rule([{"type": "first_seen"}], name="a")
    good = make_rule([{"type": "first_seen"}], name="b")
    original = rules_module.evaluate_rule

    def flaky(rule, stored, now):
        if rule.pk == bad.pk:
            raise RuntimeError("boom")
        return original(rule, stored, now)

    monkeypatch.setattr(rules_module, "evaluate_rule", flaky)
    assert [f.rule_id for f in store()] == [good.pk]


# --- filters ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filter_", "event_kwargs", "expected"),
    [
        ({"type": "environment", "value": "production"}, {"environment": "production"}, True),
        ({"type": "environment", "value": "production"}, {"environment": "staging"}, False),
        ({"type": "level", "match": "gte", "value": "error"}, {"level": "fatal"}, True),
        ({"type": "level", "match": "gte", "value": "error"}, {"level": "error"}, True),
        ({"type": "level", "match": "gte", "value": "error"}, {"level": "warning"}, False),
        ({"type": "level", "match": "eq", "value": "warning"}, {"level": "warning"}, True),
        ({"type": "level", "match": "lte", "value": "warning"}, {"level": "info"}, True),
        ({"type": "level", "match": "lte", "value": "warning"}, {"level": "error"}, False),
        ({"type": "tag", "key": "browser", "match": "eq", "value": "Chrome"}, {"tags": {"browser": "Chrome"}}, True),
        ({"type": "tag", "key": "browser", "match": "eq", "value": "Chrome"}, {"tags": {"browser": "Firefox"}}, False),
        ({"type": "tag", "key": "browser", "match": "ne", "value": "Chrome"}, {"tags": {"browser": "Firefox"}}, True),
        ({"type": "tag", "key": "browser", "match": "ne", "value": "Chrome"}, {"tags": {"browser": "Chrome"}}, False),
        ({"type": "tag", "key": "browser", "match": "ne", "value": "Chrome"}, {}, True),
        (
            {"type": "tag", "key": "url", "match": "contains", "value": "CHECKOUT"},
            {"tags": {"url": "/checkout/1"}},
            True,
        ),
        ({"type": "tag", "key": "url", "match": "contains", "value": "cart"}, {"tags": {"url": "/checkout/1"}}, False),
        (
            {"type": "tag", "key": "url", "match": "starts_with", "value": "/check"},
            {"tags": {"url": "/checkout"}},
            True,
        ),
        (
            {"type": "tag", "key": "url", "match": "starts_with", "value": "check"},
            {"tags": {"url": "/checkout"}},
            False,
        ),
        ({"type": "tag", "key": "customer", "match": "is_set", "value": ""}, {"tags": {"customer": "acme"}}, True),
        ({"type": "tag", "key": "customer", "match": "is_set", "value": ""}, {}, False),
        ({"type": "tag", "key": "customer", "match": "not_set", "value": ""}, {}, True),
        ({"type": "release", "value": "2.1"}, {"release": "web@2.1.0"}, True),
        ({"type": "release", "value": "2.1"}, {"release": "web@3.0.0"}, False),
        ({"type": "release", "value": "2.1"}, {}, False),
        ({"type": "issue_category", "value": "error"}, {}, True),
        ({"type": "issue_category", "value": "message"}, {}, False),
    ],
)
def test_filters(make_rule, store, filter_, event_kwargs, expected):
    make_rule([{"type": "first_seen"}], filters=[filter_])
    assert bool(store(**event_kwargs)) is expected


def test_issue_category_message(make_rule, store):
    make_rule([{"type": "first_seen"}], filters=[{"type": "issue_category", "value": "message"}])
    assert len(store({"message": "Something happened", "level": "info"})) == 1
    assert store(exception_event("KeyError", "x", frames=[])) == []


def test_issue_age(make_rule, store):
    make_rule(
        [{"type": "event_frequency", "value": 0, "interval": "1d"}],
        filters=[{"type": "issue_age", "comparison": "older", "value": 2, "unit": "day"}],
    )
    assert store() == []  # brand new issue
    Issue.objects.update(first_seen=timezone.now() - timedelta(days=3))
    assert len(store()) == 1


def test_issue_age_newer(make_rule, store):
    make_rule(
        [{"type": "event_frequency", "value": 0, "interval": "1d"}],
        filters=[{"type": "issue_age", "comparison": "newer", "value": 30, "unit": "minute"}],
    )
    assert len(store()) == 1
    Issue.objects.update(first_seen=timezone.now() - timedelta(hours=1))
    assert store() == []


def test_filter_match_all_and_any(make_rule, store):
    filters = [{"type": "environment", "value": "production"}, {"type": "level", "match": "gte", "value": "fatal"}]
    all_rule = make_rule([{"type": "first_seen"}], filters=filters, filter_match="all", name="all")
    any_rule = make_rule([{"type": "first_seen"}], filters=filters, filter_match="any", name="any")
    fires = store(environment="production", level="error")
    assert [f.rule_id for f in fires] == [any_rule.pk]
    fires = store(exception_event("Other", "x", frames=[], environment="production", level="fatal"))
    assert {f.rule_id for f in fires} == {all_rule.pk, any_rule.pk}


# --- schema -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "conditions",
    [
        [],
        [{"type": "nope"}],
        [{"type": "event_frequency", "value": -1, "interval": "1h"}],
        [{"type": "event_frequency", "value": 10, "interval": "2h"}],
        [{"type": "event_frequency", "value": 1.5, "interval": "1h"}],
        [{"type": "event_unique_users", "value": True, "interval": "1h"}],
        "first_seen",
    ],
)
def test_invalid_conditions(conditions):
    with pytest.raises(SchemaError):
        normalize_conditions(conditions)


def test_conditions_are_normalized():
    assert normalize_conditions(
        [{"type": "first_seen", "junk": 1}, {"type": "event_frequency", "value": "5", "interval": "5m"}]
    ) == [
        {"type": "first_seen"},
        {"type": "event_frequency", "value": 5, "interval": "5m"},
    ]


@pytest.mark.parametrize(
    "filters",
    [
        [{"type": "environment", "value": ""}],
        [{"type": "level", "match": "gt", "value": "error"}],
        [{"type": "level", "value": "loud"}],
        [{"type": "tag", "key": "", "match": "eq", "value": "x"}],
        [{"type": "tag", "key": "a", "match": "eq", "value": ""}],
        [{"type": "tag", "key": "a", "match": "regex", "value": "x"}],
        [{"type": "issue_age", "comparison": "older", "value": 1, "unit": "year"}],
        [{"type": "issue_category", "value": "crash"}],
    ],
)
def test_invalid_filters(filters):
    with pytest.raises(SchemaError):
        normalize_filters(filters)


def test_tag_is_set_ignores_value():
    assert normalize_filters([{"type": "tag", "key": "k", "match": "is_set", "value": "zzz"}]) == [
        {"type": "tag", "key": "k", "match": "is_set", "value": ""}
    ]


@pytest.mark.parametrize(
    "actions",
    [
        [],
        [{"type": "sms"}],
        [{"type": "slack", "url": "ftp://x.example.com"}],
        [{"type": "slack", "url": "not a url"}],
        [{"type": "email", "target": "emails", "emails": ["nope"]}],
        [{"type": "email", "target": "emails", "emails": []}],
        [{"type": "email", "target": "members", "userIds": [999]}],
        [{"type": "teams", "url": "https://x.example.com/hook", "format": "xml"}],
    ],
)
def test_invalid_actions(actions):
    with pytest.raises(SchemaError):
        normalize_actions(actions, member_ids={1, 2})


def test_actions_are_normalized():
    assert normalize_actions(
        [
            {"type": "email", "target": "emails", "emails": ["B@pattern.pe", "a@pattern.pe", "b@pattern.pe"]},
            {"type": "email", "target": "members", "userIds": [2, 1, 2]},
            {"type": "teams", "url": " https://x.example.com/hook "},
            {"type": "discord", "url": "https://discord.com/api/webhooks/1/abc"},
        ],
        member_ids={1, 2},
    ) == [
        {"type": "email", "target": "emails", "emails": ["a@pattern.pe", "b@pattern.pe"]},
        {"type": "email", "target": "members", "userIds": [1, 2]},
        {"type": "teams", "url": "https://x.example.com/hook", "format": "adaptive"},
        {"type": "discord", "url": "https://discord.com/api/webhooks/1/abc"},
    ]
