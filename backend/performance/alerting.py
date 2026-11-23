"""AI metrics for metric alerts (`alerts.metric`): computed over the agent runs and opinions of a time window.

| aggregate            | value                                                              |
| -------------------- | ------------------------------------------------------------------ |
| `ai_failed_runs`     | runs that failed or had linked errors                              |
| `ai_failure_rate`    | failed runs / runs, in percent (0 when there were no runs)         |
| `ai_tokens`          | tokens of the runs (already de-duplicated per run, see `genai.py`) |
| `ai_p95_duration`    | 95th percentile of run duration, in milliseconds (0 without runs)  |
| `ai_negative_scores` | 👎 opinions (value < 0.5) received or changed in the window        |

`environment` and `agent` (run name) narrow every metric; opinions are matched to the agent through their trace.
"""

from datetime import datetime

from django.db.models import Count, Q, Sum

from . import stats
from .models import AgentRun, RunScore
from .scores import NEGATIVE_BELOW

AI_AGGREGATES = ("ai_failed_runs", "ai_failure_rate", "ai_tokens", "ai_p95_duration", "ai_negative_scores")


def ai_metric(
    project_id: int, aggregate: str, start: datetime, end: datetime, environment: str = "", agent: str = ""
) -> float:
    runs = AgentRun.objects.filter(project_id=project_id, timestamp__gt=start, timestamp__lte=end)
    if environment:
        runs = runs.filter(environment=environment)
    if agent:
        runs = runs.filter(name=agent)
    failed = Q(is_failure=True) | Q(error_count__gt=0)

    if aggregate == "ai_failed_runs":
        return float(runs.filter(failed).count())
    if aggregate == "ai_failure_rate":
        row = runs.aggregate(total=Count("id"), failed=Count("id", filter=failed))
        return round(100.0 * row["failed"] / row["total"], 2) if row["total"] else 0.0
    if aggregate == "ai_tokens":
        return float(runs.aggregate(total=Sum("total_tokens"))["total"] or 0)
    if aggregate == "ai_p95_duration":
        if not runs.exists():
            return 0.0
        p95 = stats.grouped_percentiles(runs, None, "duration_ms", (0.95,))[None].get("p95")
        return round(float(p95 or 0), 1)
    if aggregate == "ai_negative_scores":
        scores = RunScore.objects.filter(
            project_id=project_id, value__lt=NEGATIVE_BELOW, updated_at__gt=start, updated_at__lte=end
        )
        if environment:
            scores = scores.filter(environment=environment)
        if agent:
            scores = scores.filter(
                trace_id__in=AgentRun.objects.filter(project_id=project_id, name=agent).values("trace_id")
            )
        return float(scores.count())
    raise ValueError(f"unknown AI aggregate {aggregate!r}")
