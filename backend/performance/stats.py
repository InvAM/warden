"""Aggregations for the performance views (and for metric alerts, see `metrics.py`).

Percentiles:
- **PostgreSQL** (production): exact, in the database, with the ordered-set aggregate
  `percentile_cont(p) WITHIN GROUP (ORDER BY duration_ms)` (`PercentileCont` below), grouped like any aggregate.
- **SQLite** (dev/tests) has no `percentile_cont`: the same linear-interpolation percentile is computed in Python over
  the newest `WARDEN_PERFORMANCE_SAMPLE_LIMIT` rows (default 50 000) of the filtered query. Below that size both
  backends return the same numbers; above it SQLite returns an approximation from the most recent sample.
Everything else (counts, failure rate, Apdex, users, averages, histograms, time buckets) is a plain SQL aggregate
that runs on both backends.
"""

import math
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from django.db import connection
from django.db.models import Aggregate, Avg, Count, F, FloatField, Func, IntegerField, Max, Min, Q, QuerySet, Value
from django.db.models.functions import Floor

from . import conf

# period -> (seconds, bucket seconds): 60 x 1 min, 48 x 30 min, 84 x 2 h, 84 x 4 h.
PERIODS = {
    "1h": (3600, 60),
    "24h": (86400, 1800),
    "7d": (7 * 86400, 7200),
    "14d": (14 * 86400, 14400),
}
DEFAULT_PERIOD = "24h"


class PercentileCont(Aggregate):
    """PostgreSQL `percentile_cont(p) WITHIN GROUP (ORDER BY expr)`."""

    function = "PERCENTILE_CONT"
    name = "PercentileCont"
    template = "%(function)s(%(percentile)s) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()

    def __init__(self, expression, percentile: float, **extra):
        if not 0 <= percentile <= 1:
            raise ValueError("percentile must be within [0, 1]")
        super().__init__(expression, percentile=repr(float(percentile)), **extra)


class EpochSeconds(Func):
    """Seconds since the Unix epoch of a datetime column (integer precision is enough for bucketing)."""

    output_field = FloatField()

    def as_sqlite(self, compiler, connection, **extra):
        return self.as_sql(
            compiler, connection, template="((julianday(%(expressions)s) - 2440587.5) * 86400.0)", **extra
        )

    def as_postgresql(self, compiler, connection, **extra):
        return self.as_sql(
            compiler, connection, template="EXTRACT(EPOCH FROM %(expressions)s)::double precision", **extra
        )

    def as_sql(self, compiler, connection, template=None, **extra):
        if template is None:  # other backends: not supported by Warden
            raise NotImplementedError("EpochSeconds supports SQLite and PostgreSQL only")
        return super().as_sql(compiler, connection, template=template, **extra)


def uses_percentile_cont() -> bool:
    return connection.vendor == "postgresql"


def percentile(sorted_values: list[float], p: float) -> float | None:
    """Linear interpolation between closest ranks (same definition as `percentile_cont`)."""
    if not sorted_values:
        return None
    k = (len(sorted_values) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(sorted_values[int(k)])
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo))


def pkey(p: float) -> str:
    return f"p{round(p * 100):d}"


def grouped_percentiles(
    qs: QuerySet, group: str | None, field: str, ps: Iterable[float], *, order_field: str = "-timestamp"
) -> dict:
    """{group value: {"p50": .., "p95": ..}} (group None -> key None). See the module docstring."""
    ps = list(ps)
    if uses_percentile_cont():
        aggs = {pkey(p): PercentileCont(field, p) for p in ps}
        if group is None:
            return {None: qs.aggregate(**aggs)}
        return {row[group]: {pkey(p): row[pkey(p)] for p in ps} for row in qs.order_by().values(group).annotate(**aggs)}
    columns = [group, field] if group else [field]
    rows = qs.order_by(order_field).values_list(*columns)[: conf.sample_limit()]
    values: dict = defaultdict(list)
    for row in rows:
        if group:
            values[row[0]].append(row[1])
        else:
            values[None].append(row[0])
    out = {}
    for key, items in values.items():
        items.sort()
        out[key] = {pkey(p): percentile(items, p) for p in ps}
    if group is None and None not in out:
        out[None] = {pkey(p): None for p in ps}
    return out


def window(period: str, now: datetime) -> tuple[datetime, datetime, int, int]:
    """(start, end, period seconds, bucket seconds); `end` is the next bucket boundary after now."""
    seconds, bucket = PERIODS[period]
    epoch = now.timestamp()
    end_epoch = (math.floor(epoch / bucket) + 1) * bucket
    end = datetime.fromtimestamp(end_epoch, tz=UTC)
    return end - timedelta(seconds=seconds), end, seconds, bucket


def apdex_counts(threshold_ms: float) -> dict:
    return {
        "satisfied": Count("id", filter=Q(duration_ms__lte=threshold_ms)),
        "tolerating": Count("id", filter=Q(duration_ms__gt=threshold_ms, duration_ms__lte=threshold_ms * 4)),
    }


def apdex(count: int, satisfied: int, tolerating: int) -> float | None:
    """Apdex = (satisfied + tolerating / 2) / total; satisfied <= T, tolerating <= 4T, frustrated > 4T."""
    if not count:
        return None
    return round((satisfied + tolerating / 2) / count, 4)


def rate(part: int, total: int) -> float | None:
    return round(part / total, 4) if total else None


def summary_aggregates(threshold_ms: float) -> dict:
    return {
        "count": Count("id"),
        "failures": Count("id", filter=Q(is_failure=True)),
        "users": Count("user_key", distinct=True, filter=~Q(user_key="")),
        "avg": Avg("duration_ms"),
        "max": Max("duration_ms"),
        "last_seen": Max("timestamp"),
        **apdex_counts(threshold_ms),
    }


def stats_dict(row: dict, pcts: dict, minutes: float) -> dict:
    count = row["count"] or 0
    return {
        "count": count,
        "tpm": round(count / minutes, 4) if minutes else None,
        "avg": _round(row.get("avg")),
        "max": _round(row.get("max")),
        "p50": _round(pcts.get("p50")),
        "p75": _round(pcts.get("p75")),
        "p95": _round(pcts.get("p95")),
        "p99": _round(pcts.get("p99")),
        "failureRate": rate(row.get("failures") or 0, count),
        "apdex": apdex(count, row.get("satisfied") or 0, row.get("tolerating") or 0),
        "users": row.get("users") or 0,
    }


def _round(value) -> float | None:
    return None if value is None else round(float(value), 3)


def overall_stats(qs: QuerySet, threshold_ms: float, minutes: float) -> dict:
    row = qs.aggregate(**summary_aggregates(threshold_ms))
    pcts = grouped_percentiles(qs, None, "duration_ms", (0.5, 0.75, 0.95, 0.99))[None]
    return stats_dict(row, pcts, minutes)


def transaction_groups(qs: QuerySet, threshold_ms: float, minutes: float, limit: int = 1000) -> list[dict]:
    """Per transaction name stats, for the `limit` names with the most transactions."""
    rows = list(
        qs.order_by()
        .values("name")
        .annotate(op=Max("op"), **summary_aggregates(threshold_ms))
        .order_by("-count", "name")[:limit]
    )
    if not rows:
        return []
    names = [r["name"] for r in rows]
    pcts = grouped_percentiles(qs.filter(name__in=names), "name", "duration_ms", (0.5, 0.75, 0.95))
    out = []
    for row in rows:
        item = {"name": row["name"], "op": row["op"], "lastSeen": row["last_seen"]}
        item.update(stats_dict(row, pcts.get(row["name"], {}), minutes))
        out.append(item)
    return out


def bucket_expression(field: str, start: datetime, bucket_seconds: int):
    return Floor(
        (EpochSeconds(F(field)) - Value(start.timestamp())) / Value(float(bucket_seconds)),
        output_field=IntegerField(),
    )


def time_series(qs: QuerySet, start: datetime, period_seconds: int, bucket_seconds: int) -> list[dict]:
    """Throughput, p95 and failure rate per bucket (oldest first)."""
    n = period_seconds // bucket_seconds
    annotated = qs.order_by().annotate(bucket=bucket_expression("timestamp", start, bucket_seconds))
    rows = {
        int(r["bucket"]): r
        for r in annotated.values("bucket").annotate(count=Count("id"), failures=Count("id", filter=Q(is_failure=True)))
        if r["bucket"] is not None
    }
    p95 = grouped_percentiles(annotated, "bucket", "duration_ms", (0.95,))
    points = []
    for i in range(n):
        row = rows.get(i)
        count = row["count"] if row else 0
        points.append(
            {
                "t": start + timedelta(seconds=i * bucket_seconds),
                "count": count,
                "tpm": round(count / (bucket_seconds / 60), 4),
                "p95": _round((p95.get(i) or p95.get(float(i)) or {}).get("p95")) if count else None,
                "failureRate": rate(row["failures"], count) if row else None,
            }
        )
    return points


def histogram(qs: QuerySet, buckets: int = 30) -> dict:
    """Duration histogram between the minimum and the p99 (longer ones go to the last bucket)."""
    bounds = qs.aggregate(lo=Min("duration_ms"), hi=Max("duration_ms"))
    if bounds["lo"] is None:
        return {"bucketMs": 0, "buckets": []}
    lo = float(bounds["lo"])
    p99 = grouped_percentiles(qs, None, "duration_ms", (0.99,))[None]["p99"] or float(bounds["hi"])
    hi = max(float(p99), lo + 1)
    width = _nice_width((hi - lo) / buckets)
    lo = math.floor(lo / width) * width
    n = max(1, min(buckets, math.ceil((hi - lo) / width)))
    expr = Floor((F("duration_ms") - Value(lo)) / Value(width), output_field=IntegerField())
    counts = defaultdict(int)
    for row in qs.order_by().annotate(b=expr).values("b").annotate(c=Count("id")):
        counts[min(n - 1, max(0, int(row["b"])))] += row["c"]
    return {
        "bucketMs": width,
        "buckets": [
            {"start": round(lo + i * width, 3), "end": round(lo + (i + 1) * width, 3), "count": counts[i]}
            for i in range(n)
        ],
    }


def _nice_width(raw: float) -> float:
    if raw <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(raw))
    for step in (1, 2, 2.5, 5, 10):
        if raw <= step * exp:
            return float(step * exp)
    return float(10 * exp)
