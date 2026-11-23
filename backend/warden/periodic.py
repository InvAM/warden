"""Periodic jobs run by the `warden_worker` loop (every 5 s it runs whatever is due).

Feature apps register jobs from `AppConfig.ready()`:

    register_periodic("monitors.check_missed", check_missed_checkins, every_seconds=30)

Jobs must be idempotent and quick (they run sequentially in the worker); exceptions are logged and the
job is retried on its next turn. `warden_worker --once` runs every job once.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger("warden.worker")


@dataclass
class PeriodicJob:
    name: str
    fn: Callable[[], object]
    every_seconds: float
    last_run: float | None = None


_jobs: dict[str, PeriodicJob] = {}


def register_periodic(name: str, fn: Callable[[], object], every_seconds: float) -> None:
    _jobs[name] = PeriodicJob(name, fn, every_seconds)


def jobs() -> list[PeriodicJob]:
    return list(_jobs.values())


def _run(job: PeriodicJob, now: float) -> None:
    job.last_run = now
    try:
        job.fn()
    except Exception:
        logger.exception("periodic job %s failed", job.name)


def run_due(now: float | None = None) -> list[str]:
    """Run the jobs whose interval elapsed (all of them on the first call). Returns their names."""
    now = time.monotonic() if now is None else now
    ran = []
    for job in jobs():
        if job.last_run is None or now - job.last_run >= job.every_seconds:
            _run(job, now)
            ran.append(job.name)
    return ran


def run_all() -> list[str]:
    now = time.monotonic()
    for job in jobs():
        _run(job, now)
    return [job.name for job in jobs()]
