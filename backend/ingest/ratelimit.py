"""Per-project event rate limit: a counter per wall-clock minute, stored in the database so every
gunicorn worker shares it."""

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from orgs.models import Project, RateLimitWindow

from .errors import RateLimited


def effective_limit(project: Project) -> int:
    """Events per minute allowed for the project; 0 means unlimited."""
    if project.rate_limit_per_minute is not None:
        return project.rate_limit_per_minute
    return settings.WARDEN_DEFAULT_RATE_LIMIT


def consume(project: Project, events: int) -> None:
    """Count `events` against the current minute and raise RateLimited when the limit is exceeded.

    The whole batch is rejected if it does not fit: the SDK backs off and retries later."""
    limit = effective_limit(project)
    if not limit:
        return
    now = timezone.now()
    window = now.replace(second=0, microsecond=0)
    windows = RateLimitWindow.objects.filter(project=project, window_start=window)
    with transaction.atomic():
        if not windows.update(count=F("count") + events):
            try:
                with transaction.atomic():
                    RateLimitWindow.objects.create(project=project, window_start=window, count=events)
            except IntegrityError:
                # Another worker created the window first.
                windows.update(count=F("count") + events)
        count = windows.values_list("count", flat=True).get()
    if count > limit:
        raise RateLimited(retry_after=max(1, 60 - now.second))
