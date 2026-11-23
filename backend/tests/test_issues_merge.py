"""issues-workflow: merge / unmerge and how ingestion routes merged fingerprints."""

import time

import pytest

from ingest.processing import process_event
from issues.merge import MergeError, find_issue_for_hash, issue_hashes, merge_issues, unmerge
from issues.models import Activity, ActivityKind, Event, GroupHash, Issue, IssueBookmark, IssueStatus, IssueSubscription

from .conftest import exception_event

NOW = time.time()


def ev(exc_type, **extra):
    return exception_event(exc_type, f"{exc_type} happened", frames=[], **extra)


def send(project, exc_type, n=1, start=NOW - 3600, **extra):
    result = None
    for i in range(n):
        result = process_event(project, ev(exc_type, timestamp=start + i, **extra))
    return Issue.objects.get(pk=result.issue_id)


@pytest.fixture
def trio(project):
    a = send(project, "AlphaError", 3, start=NOW - 7200, release="1.0")
    b = send(project, "BetaError", 5, start=NOW - 3600, release="2.0")
    c = send(project, "GammaError", 1, start=NOW - 60)
    return a, b, c


@pytest.fixture
def merge_url(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/issues/merge"


@pytest.fixture
def issue_url(org, project):
    return lambda issue, suffix="": f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}{suffix}"


def test_merge_moves_everything_into_the_busiest_issue(api, member, admin_user, trio, merge_url):
    a, b, c = trio
    Activity.objects.create(issue=a, kind=ActivityKind.NOTE, user=member, data={"text": "nota de A"})
    Activity.objects.create(issue=a, kind=ActivityKind.SET_IGNORED, user=member)
    IssueBookmark.objects.create(issue=a, user=member)
    IssueBookmark.objects.create(issue=b, user=member)
    IssueSubscription.objects.create(issue=c, user=admin_user)
    Issue.objects.filter(pk=c.pk).update(assigned_to=admin_user)

    response = api(member).post(merge_url, {"ids": [a.pk, b.pk, c.pk]}, format="json")
    assert response.status_code == 200, response.content
    assert response.json() == {"primaryId": b.pk, "shortId": "BACKEND-2", "merged": 2}

    assert list(Issue.objects.values_list("pk", flat=True)) == [b.pk]
    b.refresh_from_db()
    assert Event.objects.filter(issue=b).count() == 9
    assert b.times_seen == 9
    assert b.first_seen == a.first_seen and b.last_seen == c.last_seen
    assert b.first_release == "1.0" and b.last_release == "2.0"  # c had no release
    assert b.assigned_to == admin_user  # adopted: the primary had none
    assert set(GroupHash.objects.filter(issue=b).values_list("hash", flat=True)) == {a.fingerprint, c.fingerprint}
    assert list(Activity.objects.filter(issue=b, kind=ActivityKind.NOTE).values_list("data", flat=True)) == [
        {"text": "nota de A"}
    ]
    assert not Activity.objects.filter(kind=ActivityKind.SET_IGNORED).exists()  # other history goes with the issue
    assert IssueBookmark.objects.filter(issue=b, user=member).count() == 1
    assert IssueSubscription.objects.filter(issue=b, user=admin_user, active=True).exists()
    merge = Activity.objects.get(issue=b, kind=ActivityKind.MERGE)
    assert merge.user == member
    assert {m["shortId"] for m in merge.data["issues"]} == {"BACKEND-1", "BACKEND-3"}


def test_merge_with_explicit_primary_keeps_its_status_and_assignee(api, member, admin_user, trio, merge_url):
    a, b, c = trio
    Issue.objects.filter(pk=c.pk).update(status=IssueStatus.RESOLVED, assigned_to=member)
    Issue.objects.filter(pk=a.pk).update(assigned_to=admin_user)
    response = api(member).post(merge_url, {"ids": [a.pk, c.pk], "primaryId": c.pk}, format="json")
    assert response.json()["primaryId"] == c.pk
    c.refresh_from_db()
    assert c.status == IssueStatus.RESOLVED and c.assigned_to == member and c.times_seen == 4


@pytest.mark.parametrize("payload", [{"ids": [1]}, {"ids": []}, {"ids": "x"}, {}])
def test_merge_payload_validation(api, member, merge_url, payload):
    assert api(member).post(merge_url, payload, format="json").status_code == 400


def test_merge_errors(api, member, org, trio, merge_url):
    from orgs.services import create_project

    a, b, _ = trio
    client = api(member)
    response = client.post(merge_url, {"ids": [a.pk, a.pk]}, format="json")
    assert response.json()["detail"] == "Selecciona al menos dos issues para fusionar."
    response = client.post(merge_url, {"ids": [a.pk, b.pk], "primaryId": 999}, format="json")
    assert response.json()["detail"] == "El issue principal debe estar entre los seleccionados."
    foreign = send(create_project(org, "Other", "python"), "AlphaError")
    response = client.post(merge_url, {"ids": [a.pk, foreign.pk]}, format="json")
    assert response.status_code == 400 and response.json()["detail"] == "Algunos issues ya no existen."
    assert Issue.objects.filter(pk__in=[a.pk, b.pk, foreign.pk]).count() == 3


def test_future_events_of_merged_fingerprints_land_in_the_primary(project, member, trio):
    a, b, c = trio
    primary, _ = merge_issues(project, [a.pk, b.pk], member)
    assert primary.pk == b.pk
    result = process_event(project, ev("AlphaError"))
    assert result.issue_id == b.pk and result.outcome == "existing"
    assert Issue.objects.get(pk=b.pk).times_seen == 9
    # A resolved primary regresses when a merged fingerprint shows up again.
    Issue.objects.filter(pk=b.pk).update(status=IssueStatus.RESOLVED)
    result = process_event(project, ev("AlphaError"))
    assert result.outcome == "regression" and result.issue_id == b.pk
    # Unrelated groups still get their own issue.
    assert process_event(project, ev("NewError")).outcome == "new"


def test_chained_merges_keep_every_alias(project, member, trio):
    a, b, c = trio
    merge_issues(project, [a.pk, c.pk], member, primary_id=a.pk)
    primary, _ = merge_issues(project, [a.pk, b.pk], member, primary_id=b.pk)
    assert set(GroupHash.objects.filter(issue=primary).values_list("hash", flat=True)) == {a.fingerprint, c.fingerprint}
    assert process_event(project, ev("GammaError")).issue_id == b.pk
    assert find_issue_for_hash(project, c.fingerprint).pk == b.pk
    assert find_issue_for_hash(project, "0" * 40) is None


def test_hashes_endpoint(api, member, project, trio, issue_url):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk], member)
    rows = api(member).get(issue_url(b, "/hashes")).json()["results"]
    assert [(r["hash"], r["isPrimary"], r["eventCount"]) for r in rows] == [
        (b.fingerprint, True, 5),
        (a.fingerprint, False, 3),
    ]
    assert rows[1]["title"] == "AlphaError: AlphaError happened"
    assert rows[1]["latestEventId"] and rows[1]["lastSeen"].endswith("Z")


def test_unmerge_splits_events_into_a_new_issue(api, member, project, trio, issue_url):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk, c.pk], member)
    response = api(member).post(issue_url(b, "/unmerge"), {"hashes": [a.fingerprint]}, format="json")
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["moved"] == 3 and data["shortId"] == "BACKEND-4"
    new = Issue.objects.get(pk=data["newIssueId"])
    assert new.fingerprint == a.fingerprint and new.title == "AlphaError: AlphaError happened"
    assert new.times_seen == 3 and new.status == IssueStatus.UNRESOLVED
    assert new.first_seen == a.first_seen and new.last_seen == a.last_seen
    assert new.first_release == new.last_release == "1.0"
    assert new.metadata["type"] == "AlphaError"
    assert Event.objects.filter(issue=new).count() == 3
    assert all(e["hash"] == a.fingerprint for e in Event.objects.filter(issue=new).values_list("data", flat=True))
    b.refresh_from_db()
    assert b.times_seen == 6 and b.first_seen == Event.objects.filter(issue=b).order_by("timestamp")[0].timestamp
    assert b.first_release == "2.0"
    assert set(GroupHash.objects.filter(issue=b).values_list("hash", flat=True)) == {c.fingerprint}
    assert not GroupHash.objects.filter(issue=new).exists()
    # Routing follows the split.
    assert process_event(project, ev("AlphaError")).issue_id == new.pk
    assert process_event(project, ev("GammaError")).issue_id == b.pk
    # Activity on both sides.
    source = Activity.objects.get(issue=b, kind=ActivityKind.UNMERGE)
    assert source.data["newIssue"]["id"] == new.pk and source.data["events"] == 3 and source.user == member
    target = Activity.objects.get(issue=new, kind=ActivityKind.UNMERGE_FROM)
    assert target.data["source"]["id"] == b.pk and target.data["hashes"] == [a.fingerprint]


def test_unmerge_several_hashes_keeps_them_together(project, member, trio):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk, c.pk], member)
    new, moved = unmerge(Issue.objects.get(pk=b.pk), [a.fingerprint, c.fingerprint], member)
    assert moved == 4
    assert new.fingerprint == a.fingerprint  # the busiest hash becomes the fingerprint
    assert list(GroupHash.objects.filter(issue=new).values_list("hash", flat=True)) == [c.fingerprint]
    assert process_event(project, ev("GammaError")).issue_id == new.pk


def test_unmerge_the_primary_fingerprint_promotes_an_alias(project, member, trio):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk, c.pk], member)
    source = Issue.objects.get(pk=b.pk)
    new, moved = unmerge(source, [b.fingerprint], member)
    assert moved == 5 and new.fingerprint == b.fingerprint
    source.refresh_from_db()
    assert source.fingerprint == a.fingerprint  # busiest remaining hash
    assert list(GroupHash.objects.filter(issue=source).values_list("hash", flat=True)) == [c.fingerprint]
    assert process_event(project, ev("BetaError")).issue_id == new.pk
    assert process_event(project, ev("AlphaError")).issue_id == source.pk


def test_unmerge_errors(api, member, project, trio, issue_url):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk], member)
    client = api(member)
    response = client.post(issue_url(b, "/unmerge"), {"hashes": [a.fingerprint, b.fingerprint]}, format="json")
    assert response.json()["detail"] == "Debes dejar al menos un fingerprint en el issue."
    response = client.post(issue_url(b, "/unmerge"), {"hashes": [c.fingerprint]}, format="json")
    assert response.json()["detail"] == "Algunos fingerprints no pertenecen a este issue."
    assert client.post(issue_url(b, "/unmerge"), {"hashes": []}, format="json").status_code == 400
    assert client.post(issue_url(b, "/unmerge"), {"hashes": ["not-hex!"]}, format="json").status_code == 400
    with pytest.raises(MergeError):
        unmerge(b, [], member)
    assert Issue.objects.count() == 2


def test_unmerge_hash_without_events_just_detaches_it(project, member, trio):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk], member)
    Event.objects.filter(data__hash=a.fingerprint).delete()  # e.g. retention
    new, moved = unmerge(Issue.objects.get(pk=b.pk), [a.fingerprint], member)
    assert new is None and moved == 0
    assert not GroupHash.objects.exists()
    result = process_event(project, ev("AlphaError"))
    assert result.outcome == "new" and result.issue_id != b.pk
    assert Activity.objects.get(issue=b, kind=ActivityKind.UNMERGE).data["newIssue"] is None


def test_issue_hashes_counts_events_without_recorded_hash_under_the_fingerprint(project, trio):
    a, _, _ = trio
    event = Event.objects.filter(issue=a).first()
    event.data.pop("hash")
    event.save()
    rows = issue_hashes(a)
    assert [(r["hash"], r["eventCount"]) for r in rows] == [(a.fingerprint, 3)]


def test_merge_then_unmerge_round_trip_keeps_short_ids_unique(project, member, trio):
    a, b, c = trio
    merge_issues(project, [a.pk, b.pk], member)
    new, _ = unmerge(Issue.objects.get(pk=b.pk), [a.fingerprint], member)
    project.refresh_from_db()
    assert new.short_id == project.issue_counter == 4
    assert sorted(Issue.objects.values_list("short_id", flat=True)) == [2, 3, 4]
