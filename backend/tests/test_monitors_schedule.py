from datetime import UTC, datetime

import pytest

from monitors.schedule import Schedule, ScheduleError, parse_schedule, validate_crontab, validate_timezone


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def cron(expr: str, tz: str = "UTC") -> Schedule:
    return parse_schedule({"type": "crontab", "value": expr}, tz)


def test_crontab_next_is_strictly_after():
    schedule = cron("0 * * * *")
    assert schedule.next_after(utc(2026, 5, 1, 10, 0)) == utc(2026, 5, 1, 11, 0)
    assert schedule.next_after(utc(2026, 5, 1, 10, 0, 1)) == utc(2026, 5, 1, 11, 0)
    assert schedule.next_after(utc(2026, 5, 1, 10, 59, 59)) == utc(2026, 5, 1, 11, 0)


def test_crontab_upcoming_and_weekday_names():
    schedule = cron("30 9 * * MON-FRI")
    runs = schedule.upcoming(utc(2026, 10, 16, 12, 0), 3)  # Friday afternoon
    assert runs == [utc(2026, 10, 19, 9, 30), utc(2026, 10, 20, 9, 30), utc(2026, 10, 21, 9, 30)]


def test_crontab_nicknames_and_whitespace():
    assert validate_crontab("@daily") == "0 0 * * *"
    assert validate_crontab("  */5   *  * * * ") == "*/5 * * * *"
    assert cron("@hourly").next_after(utc(2026, 1, 1, 0, 30)) == utc(2026, 1, 1, 1, 0)


@pytest.mark.parametrize("expr", ["", "* * * *", "* * * * * *", "61 * * * *", "nonsense", "0 25 * * *"])
def test_invalid_crontabs(expr):
    with pytest.raises(ScheduleError):
        validate_crontab(expr)


def test_crontab_in_timezone():
    # 09:00 in Lima (UTC-5, no DST) is 14:00 UTC.
    schedule = cron("0 9 * * *", "America/Lima")
    assert schedule.next_after(utc(2026, 6, 1, 13, 0)) == utc(2026, 6, 1, 14, 0)
    assert schedule.next_after(utc(2026, 6, 1, 14, 0)) == utc(2026, 6, 2, 14, 0)


def test_crontab_keeps_wall_clock_across_dst():
    # 09:00 New York: EST (UTC-5) before 2026-03-08, EDT (UTC-4) after.
    schedule = cron("0 9 * * *", "America/New_York")
    assert schedule.next_after(utc(2026, 3, 7, 15, 0)) == utc(2026, 3, 8, 13, 0)
    assert schedule.next_after(utc(2026, 3, 6, 15, 0)) == utc(2026, 3, 7, 14, 0)
    # Fall back on 2026-11-01.
    assert schedule.next_after(utc(2026, 10, 31, 14, 0)) == utc(2026, 11, 1, 14, 0)


def test_crontab_nonexistent_local_time_is_shifted_forward():
    # 02:30 does not exist on 2026-03-08 in New York: expected one gap later (03:30 EDT = 07:30 UTC).
    schedule = cron("30 2 * * *", "America/New_York")
    assert schedule.next_after(utc(2026, 3, 7, 12, 0)) == utc(2026, 3, 8, 7, 30)
    assert schedule.next_after(utc(2026, 3, 8, 7, 30)) == utc(2026, 3, 9, 6, 30)


def test_crontab_ambiguous_local_time_runs_once():
    # 01:30 happens twice on 2026-11-01 in New York: expected only at the first occurrence (EDT).
    schedule = cron("30 1 * * *", "America/New_York")
    first = schedule.next_after(utc(2026, 10, 31, 12, 0))
    assert first == utc(2026, 11, 1, 5, 30)
    assert schedule.next_after(first) == utc(2026, 11, 2, 6, 30)


def test_hourly_crontab_through_spring_forward_never_repeats():
    schedule = cron("0 * * * *", "America/New_York")
    runs = schedule.upcoming(utc(2026, 3, 8, 5, 30), 4)  # 00:30 EST
    assert runs == [utc(2026, 3, 8, 6, 0), utc(2026, 3, 8, 7, 0), utc(2026, 3, 8, 8, 0), utc(2026, 3, 8, 9, 0)]
    assert len(set(runs)) == len(runs)


@pytest.mark.parametrize(
    ("value", "unit", "after", "expected"),
    [
        (15, "minute", utc(2026, 1, 1, 10, 0), utc(2026, 1, 1, 10, 15)),
        (2, "hour", utc(2026, 1, 1, 23, 0), utc(2026, 1, 2, 1, 0)),
        (1, "day", utc(2026, 1, 1, 10, 0), utc(2026, 1, 2, 10, 0)),
        (2, "week", utc(2026, 1, 1, 10, 0), utc(2026, 1, 15, 10, 0)),
        (1, "month", utc(2026, 1, 31, 10, 0), utc(2026, 2, 28, 10, 0)),
        (1, "year", utc(2028, 2, 29, 10, 0), utc(2029, 2, 28, 10, 0)),
    ],
)
def test_interval_math(value, unit, after, expected):
    schedule = parse_schedule({"type": "interval", "value": value, "unit": unit})
    assert schedule.next_after(after) == expected


def test_daily_interval_keeps_local_time_across_dst_but_hours_do_not():
    daily = parse_schedule({"type": "interval", "value": 1, "unit": "day"}, "America/New_York")
    # 2026-03-07 09:00 EST -> 2026-03-08 09:00 EDT (23 real hours).
    assert daily.next_after(utc(2026, 3, 7, 14, 0)) == utc(2026, 3, 8, 13, 0)
    hourly = parse_schedule({"type": "interval", "value": 24, "unit": "hour"}, "America/New_York")
    assert hourly.next_after(utc(2026, 3, 7, 14, 0)) == utc(2026, 3, 8, 14, 0)


def test_parse_schedule_shapes():
    assert parse_schedule("*/10 * * * *").as_config() == {"type": "crontab", "value": "*/10 * * * *"}
    assert parse_schedule([3, "hours"]).as_config() == {"type": "interval", "value": 3, "unit": "hour"}
    assert parse_schedule({"type": "interval", "value": "5", "unit": "minute"}).interval_value == 5


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"type": "weird", "value": "x"},
        {"type": "interval", "value": 0, "unit": "hour"},
        {"type": "interval", "value": 1, "unit": "fortnight"},
        {"type": "interval", "value": True, "unit": "hour"},
    ],
)
def test_parse_schedule_rejects(raw):
    with pytest.raises(ScheduleError):
        parse_schedule(raw)


def test_timezones():
    assert validate_timezone("America/Lima") == "America/Lima"
    assert validate_timezone(None) == "UTC"
    assert validate_timezone("utc") == "UTC"
    with pytest.raises(ScheduleError):
        validate_timezone("Mars/Olympus")
    with pytest.raises(ScheduleError):
        parse_schedule("0 * * * *", "../../etc/passwd")


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValueError):
        cron("* * * * *").next_after(datetime(2026, 1, 1))
