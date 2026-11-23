import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from alerts.worker import cleanup, process_notifications
from warden.periodic import run_all, run_due

logger = logging.getLogger("warden.worker")

POLL_SECONDS = 5
CLEANUP_INTERVAL_SECONDS = 24 * 3600


class Command(BaseCommand):
    help = "Deliver queued alert notifications every 5 s, run periodic jobs and apply event retention once a day."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process the queue and cleanup once, then exit.")

    def handle(self, *args, once=False, **options):
        if once:
            stats = cleanup()
            jobs = run_all()
            sent = process_notifications(limit=10_000)
            if jobs:
                self.stdout.write(f"periodic jobs run: {', '.join(jobs)}")
            self.stdout.write(
                f"notifications processed: {sent}; deleted events: {stats['events']}, issues: {stats['issues']}"
            )
            return

        self._stop = False
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self._request_stop)
        logger.info("warden worker started")
        last_cleanup = 0.0
        while not self._stop:
            try:
                close_old_connections()
                if time.monotonic() - last_cleanup >= CLEANUP_INTERVAL_SECONDS or last_cleanup == 0.0:
                    cleanup()
                    last_cleanup = time.monotonic()
                run_due()
                process_notifications()
            except Exception:
                logger.exception("worker iteration failed")
            self._sleep(POLL_SECONDS)
        logger.info("warden worker stopped")

    def _request_stop(self, signum, frame):
        self._stop = True

    def _sleep(self, seconds: float):
        deadline = time.monotonic() + seconds
        while not self._stop and time.monotonic() < deadline:
            time.sleep(0.2)
