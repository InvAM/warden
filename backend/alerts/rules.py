"""Issue alert rule evaluation, run from the `register_event_stored` ingest hook.

Per stored event: load the project's enabled rules (one query), then for each rule evaluate the cheap
conditions first (outcome / status), the filters (in-memory, on the event), and only then the
frequency conditions, which need a query. Frequency queries are bounded: they count at most
`threshold + 1` rows of the (issue, timestamp) index, and they are skipped when the issue has not been
seen more than `threshold` times overall or when the rule is still inside its action interval for the
issue. The fire itself (history + outbox row) happens under a row lock on the rule, so concurrent events
of the same issue do not notify twice within the interval.
"""

import logging
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from ingest.hooks import IngestContext, StoredEvent
from issues.models import LEVELS, Event, Issue, IssueStatus

from .models import AlertRule, MatchMode, Notification, NotificationKind, RuleFireHistory
from .schema import AGE_UNITS, INTERVALS

logger = logging.getLogger("warden.alerts")

# Higher = more severe.
LEVEL_RANK = {name: len(LEVELS) - i for i, name in enumerate(LEVELS)}  # fatal 5 ... debug 1
FREQUENCY_CONDITIONS = {"event_frequency", "event_unique_users"}


def level_rank(level: str) -> int:
    level = (level or "error").lower()
    if level == "warn":
        level = "warning"
    return LEVEL_RANK.get(level, LEVEL_RANK["error"])


# --- conditions -------------------------------------------------------------------------------


def _state_condition(condition: dict, issue: Issue, outcome: str) -> bool:
    kind = condition["type"]
    if kind == "first_seen":
        return outcome == "new"
    if kind == "regression":
        return outcome == "regression"
    if kind == "reappeared":
        return issue.status == IssueStatus.IGNORED
    return False


def count_events(issue: Issue, since: datetime, until: datetime, limit: int) -> int:
    """Events of the issue in [since, until], counting at most `limit` rows (index range scan)."""
    ids = Event.objects.filter(issue=issue, timestamp__gte=since, timestamp__lte=until).values("id")[:limit]
    return ids.count()


def count_users(issue: Issue, since: datetime, until: datetime, limit: int) -> int:
    keys = (
        Event.objects.filter(issue=issue, timestamp__gte=since, timestamp__lte=until)
        .exclude(user_key="")
        .values_list("user_key", flat=True)
        .distinct()[:limit]
    )
    return len(list(keys))


def _frequency_condition(condition: dict, issue: Issue, now: datetime) -> bool:
    threshold = int(condition["value"])
    # Cheap pre-check: an issue seen <= threshold times can never have more in a window.
    if issue.times_seen <= threshold:
        return False
    since = now - INTERVALS[condition["interval"]]
    if condition["type"] == "event_frequency":
        return count_events(issue, since, now, threshold + 1) > threshold
    return count_users(issue, since, now, threshold + 1) > threshold


# --- filters ----------------------------------------------------------------------------------


def _tag_values(event: Event, key: str) -> list[str]:
    out = []
    for pair in event.tags or []:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2 and str(pair[0]) == key:
            out.append(str(pair[1]))
    return out


def _filter_passes(item: dict, event: Event, issue: Issue, now: datetime) -> bool:
    kind = item["type"]
    if kind == "environment":
        return (event.environment or "") == item["value"]
    if kind == "level":
        have, want = level_rank(event.level), level_rank(item["value"])
        return {"gte": have >= want, "eq": have == want, "lte": have <= want}[item.get("match", "gte")]
    if kind == "tag":
        values = _tag_values(event, item["key"])
        match, wanted = item.get("match", "eq"), item.get("value", "")
        if match == "is_set":
            return bool(values)
        if match == "not_set":
            return not values
        if match == "eq":
            return wanted in values
        if match == "ne":
            return wanted not in values
        lowered = wanted.lower()
        if match == "contains":
            return any(lowered in v.lower() for v in values)
        if match == "starts_with":
            return any(v.lower().startswith(lowered) for v in values)
        return False
    if kind == "release":
        return bool(event.release) and item["value"].lower() in event.release.lower()
    if kind == "issue_age":
        age = now - issue.first_seen
        limit = AGE_UNITS[item.get("unit", "day")] * int(item["value"])
        return age > limit if item["comparison"] == "older" else age < limit
    if kind == "issue_category":
        has_exception = bool(((event.data or {}).get("exception") or {}).get("values"))
        return has_exception if item["value"] == "error" else not has_exception
    return False


def filters_pass(rule: AlertRule, event: Event, issue: Issue, now: datetime) -> bool:
    if not rule.filters:
        return True
    results = (_filter_passes(f, event, issue, now) for f in rule.filters)
    return all(results) if rule.filter_match == MatchMode.ALL else any(results)


# --- evaluation -------------------------------------------------------------------------------


def _throttled(rule: AlertRule, issue: Issue, now: datetime) -> bool:
    if not rule.frequency:
        return False
    since = now - timedelta(minutes=rule.frequency)
    return RuleFireHistory.objects.filter(rule=rule, issue=issue, fired_at__gt=since).exists()


def evaluate_rule(rule: AlertRule, stored: StoredEvent, now: datetime) -> list[str] | None:
    """Return the matched condition types when the rule should fire (before throttling), else None."""
    event, issue, outcome = stored.event, stored.issue, stored.outcome
    conditions = rule.conditions or []
    if not conditions:
        return None
    match_all = rule.match == MatchMode.ALL
    ignored = issue.status == IssueStatus.IGNORED

    cheap = [c for c in conditions if c["type"] not in FREQUENCY_CONDITIONS]
    costly = [c for c in conditions if c["type"] in FREQUENCY_CONDITIONS]
    matched: list[str] = []
    for condition in cheap:
        ok = _state_condition(condition, issue, outcome)
        if ok:
            matched.append(condition["type"])
        elif match_all:
            return None
    # Ignored issues only alert through "reappeared".
    if ignored and "reappeared" not in matched:
        return None
    if not filters_pass(rule, event, issue, now):
        return None
    if costly:
        if not match_all and matched:
            return matched  # already firing; no need to count
        if _throttled(rule, issue, now):
            return None
        for condition in costly:
            if _frequency_condition(condition, issue, now):
                matched.append(condition["type"])
                if not match_all:
                    break
            elif match_all:
                return None
    return matched or None


def fire_rule(rule: AlertRule, stored: StoredEvent, reasons: list[str], now: datetime) -> RuleFireHistory | None:
    """Record the fire and queue the notification, unless the rule fired for the issue within its interval."""
    with transaction.atomic():
        # Serializes concurrent fires of the same rule (interval check + insert).
        locked = AlertRule.objects.select_for_update().filter(pk=rule.pk, enabled=True).first()
        if locked is None or _throttled(locked, stored.issue, now):
            return None
        notification = None
        if locked.actions:
            notification = Notification.objects.create(
                project_id=locked.project_id,
                issue=stored.issue,
                kind=NotificationKind.ISSUE_ALERT,
                rule=locked,
                actions=locked.actions,
                payload={
                    "ruleId": locked.pk,
                    "ruleName": locked.name,
                    "reasons": reasons,
                    "eventId": stored.event.event_id,
                    "environment": stored.event.environment,
                },
            )
        fire = RuleFireHistory.objects.create(
            rule=locked,
            project_id=locked.project_id,
            issue=stored.issue,
            event_id=stored.event.event_id,
            fired_at=now,
            reasons=reasons,
            notification=notification,
        )
        AlertRule.objects.filter(pk=locked.pk).update(last_fired_at=now)
    return fire


def process_stored_event(stored: StoredEvent, now: datetime | None = None) -> list[RuleFireHistory]:
    now = now or timezone.now()
    rules = list(AlertRule.objects.filter(project_id=stored.event.project_id, enabled=True).order_by("id"))
    fires = []
    for rule in rules:
        try:
            reasons = evaluate_rule(rule, stored, now)
            if reasons:
                fire = fire_rule(rule, stored, reasons, now)
                if fire is not None:
                    fires.append(fire)
        except Exception:
            logger.exception("alert rule %s failed for event %s", rule.pk, stored.event.event_id)
    return fires


def on_event_stored(ctx: IngestContext | None, stored: StoredEvent) -> None:
    """`register_event_stored` hook."""
    process_stored_event(stored, ctx.now if ctx is not None and ctx.now else None)
