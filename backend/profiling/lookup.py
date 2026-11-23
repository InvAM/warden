"""Lookups for other features (performance/tracing, issues) to link transactions, traces and events to profiles.

    from profiling.lookup import profile_for_transaction, profiles_for_trace, chunks_for_profiler

All functions take a project id and return `ProfileRef`s (newest first); `ProfileRef.path` is the SPA route
of the profile relative to `/:org/:project` (e.g. `profiling/profiles/<profileId>`). They never raise for
unknown ids (empty result / None). The web API exposes the same lookups:
`GET /api/orgs/{org}/projects/{project}/profiling/profiles?traceId=…|transactionId=…|profilerId=…`.
"""

from dataclasses import dataclass
from datetime import datetime

from ingest.normalize import normalize_event_id

from .models import Profile


@dataclass(frozen=True)
class ProfileRef:
    profile_id: str
    kind: str  # "transaction" | "chunk"
    transaction_name: str
    transaction_id: str
    trace_id: str
    profiler_id: str
    timestamp: datetime
    duration_ns: int

    @property
    def path(self) -> str:
        return f"profiling/profiles/{self.profile_id}"


def _ref(p: Profile) -> ProfileRef:
    return ProfileRef(
        profile_id=p.profile_id,
        kind=p.kind,
        transaction_name=p.transaction_name,
        transaction_id=p.transaction_id,
        trace_id=p.trace_id,
        profiler_id=p.profiler_id,
        timestamp=p.timestamp,
        duration_ns=p.duration_ns,
    )


def profile_for_transaction(project_id: int, transaction_id: str) -> ProfileRef | None:
    """The transaction profile recorded for a transaction event (its `event_id`)."""
    txn = normalize_event_id(transaction_id)
    if not txn:
        return None
    row = Profile.objects.filter(project_id=project_id, transaction_id=txn).order_by("-timestamp").first()
    return _ref(row) if row else None


def profiles_for_trace(project_id: int, trace_id: str, limit: int = 50) -> list[ProfileRef]:
    """Transaction profiles of a trace (`contexts.trace.trace_id`)."""
    trace = normalize_event_id(trace_id)
    if not trace:
        return []
    rows = Profile.objects.filter(project_id=project_id, trace_id=trace).order_by("-timestamp")[:limit]
    return [_ref(p) for p in rows]


def chunks_for_profiler(
    project_id: int, profiler_id: str, start: datetime | None = None, end: datetime | None = None, limit: int = 50
) -> list[ProfileRef]:
    """Continuous-profiling chunks of a profiler session (`contexts.profile.profiler_id` of a transaction /
    span data `profiler_id`), optionally overlapping [start, end]."""
    profiler = normalize_event_id(profiler_id)
    if not profiler:
        return []
    rows = Profile.objects.filter(project_id=project_id, profiler_id=profiler, kind="chunk")
    if end is not None:
        rows = rows.filter(timestamp__lte=end)
    refs = [_ref(p) for p in rows.order_by("-timestamp")[: limit * 4]]
    if start is not None:
        refs = [r for r in refs if r.timestamp.timestamp() + r.duration_ns / 1e9 >= start.timestamp()]
    return refs[:limit]
