"""Per-project transaction rate limit: same scheme as `ingest/ratelimit.py` (a shared counter per wall-clock
minute in the database) but with its own counter and limit, so error quotas and transaction quotas never
starve each other."""

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.errors import RateLimited
from orgs.models import Project

from . import conf
from .models import PerformanceSettings, TransactionRateWindow


class TransactionRateLimited(RateLimited):
    """429 limited to the `transaction` and `span` categories: SDKs keep sending errors."""

    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.detail = "El proyecto superó su límite de transacciones por minuto."
        self.args = (self.detail,)

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Retry-After": str(self.retry_after),
            "X-Sentry-Rate-Limits": f"{self.retry_after}:transaction;span:project:rate_limited",
        }


def effective_limit(project: Project) -> int:
    """Transactions per minute allowed for the project; 0 means unlimited."""
    value = (
        PerformanceSettings.objects.filter(project=project)
        .values_list("transaction_rate_limit_per_minute", flat=True)
        .first()
    )
    return value if value is not None else conf.default_rate_limit()


def consume(project: Project, count: int = 1) -> None:
    """Count `count` transactions against the current minute; raise TransactionRateLimited when over the limit."""
    limit = effective_limit(project)
    if not limit:
        return
    now = timezone.now()
    window = now.replace(second=0, microsecond=0)
    windows = TransactionRateWindow.objects.filter(project=project, window_start=window)
    with transaction.atomic():
        if not windows.update(count=F("count") + count):
            try:
                with transaction.atomic():
                    TransactionRateWindow.objects.create(project=project, window_start=window, count=count)
            except IntegrityError:
                windows.update(count=F("count") + count)
        current = windows.values_list("count", flat=True).get()
    if current > limit:
        raise TransactionRateLimited(retry_after=max(1, 60 - now.second))
