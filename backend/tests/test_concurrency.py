"""Concurrent ingestion. Meaningful on PostgreSQL (row locks); skipped on SQLite."""

import threading

import pytest
from django.db import connection, connections

from ingest.processing import process_event
from issues.models import Event, Issue
from orgs.models import Organization
from orgs.services import create_project

from .conftest import exception_event

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

THREADS = 8


@pytest.fixture(autouse=True)
def _require_postgres():
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL (set DATABASE_URL)")


def _run_concurrently(target, count):
    barrier = threading.Barrier(count)
    errors = []

    def worker(i):
        try:
            barrier.wait(timeout=10)
            target(i)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors


def test_same_group_concurrently_creates_one_issue():
    project = create_project(Organization.objects.create(name="Pattern"), "Backend", "python")
    _run_concurrently(lambda i: process_event(project, exception_event()), THREADS)
    issue = Issue.objects.get(project=project)
    assert issue.times_seen == THREADS
    assert issue.short_id == 1
    assert Event.objects.filter(issue=issue).count() == THREADS


def test_distinct_groups_get_unique_short_ids():
    project = create_project(Organization.objects.create(name="Pattern"), "Backend", "python")
    _run_concurrently(lambda i: process_event(project, exception_event(f"Error{i}", "x", frames=[])), THREADS)
    short_ids = sorted(Issue.objects.filter(project=project).values_list("short_id", flat=True))
    assert short_ids == list(range(1, THREADS + 1))


def test_duplicate_event_id_concurrently_stored_once():
    project = create_project(Organization.objects.create(name="Pattern"), "Backend", "python")
    event = exception_event()
    _run_concurrently(lambda i: process_event(project, dict(event)), THREADS)
    assert Event.objects.filter(project=project).count() == 1
    assert Issue.objects.get(project=project).times_seen == 1
