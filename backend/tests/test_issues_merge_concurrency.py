"""issues-workflow: merge / unmerge racing ingestion. Meaningful on PostgreSQL (row locks); skipped on SQLite."""

import threading

import pytest
from django.db import connection, connections

from accounts.models import User
from ingest.processing import process_event
from issues.merge import merge_issues, unmerge
from issues.models import Event, GroupHash, Issue
from orgs.models import Organization
from orgs.services import create_project

from .conftest import exception_event

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

INGEST_THREADS = 6
EVENTS_PER_THREAD = 6


@pytest.fixture(autouse=True)
def _require_postgres():
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL (set DATABASE_URL)")


def ev(exc_type):
    return exception_event(exc_type, "x", frames=[])


def _run(targets):
    barrier = threading.Barrier(len(targets))
    errors = []

    def worker(fn):
        try:
            barrier.wait(timeout=10)
            fn()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(fn,)) for fn in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert not errors, errors


def _owner_of(project) -> dict[str, int]:
    owners = dict(Issue.objects.filter(project=project).values_list("fingerprint", "pk"))
    owners.update(dict(GroupHash.objects.filter(project=project).values_list("hash", "issue_id")))
    return owners


def _assert_consistent(project, total):
    owners = _owner_of(project)
    events = list(Event.objects.filter(project=project).values_list("data__hash", "issue_id"))
    assert len(events) == total
    misplaced = [(h, issue) for h, issue in events if owners.get(h) != issue]
    assert not misplaced
    hashes = list(GroupHash.objects.filter(project=project).values_list("hash", flat=True))
    fingerprints = list(Issue.objects.filter(project=project).values_list("fingerprint", flat=True))
    assert len(set(hashes + fingerprints)) == len(hashes) + len(fingerprints)  # each hash owned once


def _setup():
    project = create_project(Organization.objects.create(name="Pattern"), "Backend", "python")
    user = User.objects.create_user(email="dev@pattern.pe")
    a = Issue.objects.get(pk=process_event(project, ev("AlphaError")).issue_id)
    b = Issue.objects.get(pk=process_event(project, ev("BetaError")).issue_id)
    return project, user, a, b


def _ingest(project):
    def send():
        for i in range(EVENTS_PER_THREAD):
            process_event(project, ev("AlphaError" if i % 2 else "BetaError"))

    return send


def test_merge_while_ingesting():
    project, user, a, b = _setup()
    _run([_ingest(project)] * INGEST_THREADS + [lambda: merge_issues(project, [a.pk, b.pk], user)])
    total = 2 + INGEST_THREADS * EVENTS_PER_THREAD
    assert Issue.objects.filter(project=project).count() == 1
    issue = Issue.objects.get(project=project)
    assert issue.times_seen == total
    _assert_consistent(project, total)


def test_unmerge_while_ingesting():
    project, user, a, b = _setup()
    merge_issues(project, [a.pk, b.pk], user, primary_id=b.pk)
    _run([_ingest(project)] * INGEST_THREADS + [lambda: unmerge(Issue.objects.get(pk=b.pk), [a.fingerprint], user)])
    total = 2 + INGEST_THREADS * EVENTS_PER_THREAD
    assert Issue.objects.filter(project=project).count() == 2
    _assert_consistent(project, total)
    for issue in Issue.objects.filter(project=project):
        assert issue.times_seen == Event.objects.filter(issue=issue).count()


def test_unmerge_primary_fingerprint_while_ingesting():
    project, user, a, b = _setup()
    merge_issues(project, [a.pk, b.pk], user, primary_id=b.pk)
    _run([_ingest(project)] * INGEST_THREADS + [lambda: unmerge(Issue.objects.get(pk=b.pk), [b.fingerprint], user)])
    assert Issue.objects.filter(project=project).count() == 2
    _assert_consistent(project, 2 + INGEST_THREADS * EVENTS_PER_THREAD)
