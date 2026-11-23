"""Schedule math for cron monitors: crontab expressions and fixed intervals, in the monitor's timezone.

Crontab rules (same as Sentry): 5 fields (`min hour dom month dow`) or a nickname (`@hourly`, `@daily`, ...),
evaluated on the wall clock of `timezone`. Across DST changes:

- a time that does not exist (spring forward gap, e.g. 02:30 in America/New_York) is expected one gap later
  (Python's `fold=0` rule: 03:30 EDT);
- a time that happens twice (fall back) is expected once, at its first occurrence.

Intervals (`{"type": "interval", "value": 2, "unit": "hour"}`) count from the previous check-in: minutes and
hours are absolute durations, days/weeks/months/years keep the wall-clock time in the monitor's timezone.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from croniter import croniter
from dateutil.relativedelta import relativedelta

INTERVAL_UNITS = ("minute", "hour", "day", "week", "month", "year")
CRON_NICKNAMES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
MAX_INTERVAL = {"minute": 525_600, "hour": 8_760, "day": 3_650, "week": 520, "month": 120, "year": 10}


class ScheduleError(ValueError):
    """Invalid schedule; the message is in Spanish (shown to users)."""


def validate_timezone(name) -> str:
    name = (name or "UTC").strip() if isinstance(name, str) else "UTC"
    if name.upper() in {"UTC", "Z", "ETC/UTC"}:
        return "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScheduleError(f"Zona horaria desconocida: {name}.") from None
    return name


def timezone_names() -> list[str]:
    return sorted(available_timezones())


def validate_crontab(expr) -> str:
    if not isinstance(expr, str) or not expr.strip():
        raise ScheduleError("La expresión crontab está vacía.")
    expr = " ".join(expr.split())
    expr = CRON_NICKNAMES.get(expr.lower(), expr)
    if len(expr.split(" ")) != 5 or not croniter.is_valid(expr):
        raise ScheduleError(f"Expresión crontab inválida: {expr}. Usa 5 campos, p. ej. «0 * * * *».")
    return expr


@dataclass(frozen=True)
class Schedule:
    type: str  # "crontab" | "interval"
    crontab: str = ""
    interval_value: int = 0
    interval_unit: str = ""
    timezone: str = "UTC"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone or "UTC")

    def next_after(self, after: datetime) -> datetime:
        """The next expected check-in strictly after `after` (aware), in UTC."""
        if after.tzinfo is None:
            raise ValueError("`after` must be timezone-aware")
        if self.type == "interval":
            return self._interval_next(after)
        return self._cron_next(after)

    def upcoming(self, after: datetime, count: int = 5) -> list[datetime]:
        out, current = [], after
        for _ in range(count):
            current = self.next_after(current)
            out.append(current)
        return out

    def describe(self) -> str:
        if self.type == "interval":
            return f"cada {self.interval_value} {self.interval_unit}"
        return self.crontab

    def as_config(self) -> dict:
        if self.type == "interval":
            return {"type": "interval", "value": self.interval_value, "unit": self.interval_unit}
        return {"type": "crontab", "value": self.crontab}

    def _cron_next(self, after: datetime) -> datetime:
        tz = self.tz
        local = after.astimezone(tz).replace(tzinfo=None)
        it = croniter(self.crontab, local)
        for _ in range(10_000):
            candidate = it.get_next(datetime).replace(tzinfo=tz).astimezone(UTC)
            if candidate > after:
                return candidate
        raise ScheduleError("No se pudo calcular la próxima ejecución.")  # pragma: no cover

    def _interval_next(self, after: datetime) -> datetime:
        n, unit = self.interval_value, self.interval_unit
        if unit == "minute":
            return (after + timedelta(minutes=n)).astimezone(UTC)
        if unit == "hour":
            return (after + timedelta(hours=n)).astimezone(UTC)
        # Calendar units: aware datetime arithmetic keeps the local wall-clock time across DST.
        local = after.astimezone(self.tz)
        delta = {
            "day": relativedelta(days=n),
            "week": relativedelta(weeks=n),
            "month": relativedelta(months=n),
            "year": relativedelta(years=n),
        }[unit]
        result = (local + delta).astimezone(UTC)
        return result if result > after else (after + timedelta(days=1)).astimezone(UTC)


def parse_schedule(raw, timezone: str = "UTC") -> Schedule:
    """Accept Sentry's shapes: `{"type": "crontab", "value": "0 * * * *"}`, `{"type": "interval", "value": 2,
    "unit": "hour"}`, a bare crontab string, or `[2, "hour"]`."""
    tz = validate_timezone(timezone)
    if isinstance(raw, str):
        return Schedule("crontab", crontab=validate_crontab(raw), timezone=tz)
    if isinstance(raw, list | tuple) and len(raw) == 2:
        raw = {"type": "interval", "value": raw[0], "unit": raw[1]}
    if not isinstance(raw, dict):
        raise ScheduleError("Falta el horario (schedule) del monitor.")
    kind = str(raw.get("type") or "").lower()
    if kind == "crontab":
        return Schedule("crontab", crontab=validate_crontab(raw.get("value")), timezone=tz)
    if kind == "interval":
        unit = str(raw.get("unit") or "").lower().rstrip("s")
        if unit not in INTERVAL_UNITS:
            raise ScheduleError("Unidad de intervalo inválida (minute, hour, day, week, month o year).")
        value = raw.get("value")
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_INTERVAL[unit]:
            raise ScheduleError("El intervalo debe ser un entero positivo.")
        return Schedule("interval", interval_value=value, interval_unit=unit, timezone=tz)
    raise ScheduleError("Tipo de horario inválido: usa «crontab» o «interval».")
