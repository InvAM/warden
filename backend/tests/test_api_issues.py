import time
from datetime import timedelta

import pytest
from django.utils import timezone

from ingest.processing import process_event
from issues.models import Event, Issue, IssueStatus
from orgs.services import create_project

from .conftest import exception_event


def ev(exc_type, **extra):
    return exception_event(exc_type, f"{exc_type} happened", frames=[], **extra)


@pytest.fixture
def seeded(project):
    """Three issues with different counts, users, environments and releases."""
    now = time.time()
    a = [
        process_event(
            project,
            ev(
                "AlphaError",
                environment="production",
                release="1.0",
                user={"id": str(i % 3)},
                timestamp=now - 60 * (i + 1),
            ),
        )
        for i in range(5)
    ]
    b = [
        process_event(
            project,
            ev("BetaError", environment="staging", release="2.0", user={"id": str(i)}, timestamp=now - 7200 - i),
        )
        for i in range(4)
    ]
    b.append(process_event(project, ev("BetaError", environment="production", release="2.0", timestamp=now - 10)))
    c = [process_event(project, ev("GammaError", environment="production", level="warning", timestamp=now - 86400 * 3))]
    return {
        "alpha": Issue.objects.get(pk=a[0].issue_id),
        "beta": Issue.objects.get(pk=b[0].issue_id),
        "gamma": Issue.objects.get(pk=c[0].issue_id),
    }


@pytest.fixture
def issues_url(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/issues"


def titles(response):
    return [r["title"].split(":")[0] for r in response.json()["results"]]


def test_issue_list_shape_and_default_sort(api, member, seeded, issues_url):
    response = api(member).get(issues_url)
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3 and data["page"] == 1 and data["pages"] == 1
    assert titles(response) == ["BetaError", "AlphaError", "GammaError"]  # lastSeen desc
    first = data["results"][0]
    assert set(first) == {
        "id",
        "shortId",
        "title",
        "culprit",
        "level",
        "platform",
        "status",
        "firstSeen",
        "lastSeen",
        "count",
        "userCount",
        "metadata",
        "series24h",
        # issues-workflow
        "assignedTo",
        "isBookmarked",
        "isSubscribed",
        "numComments",
    }
    assert first["shortId"] == "BACKEND-2"
    assert first["count"] == 5 and first["userCount"] == 4
    assert len(first["series24h"]) == 24 and sum(first["series24h"]) == 5
    assert first["metadata"] == {"type": "BetaError", "value": "BetaError happened", "filename": None, "function": None}
    assert first["lastSeen"].endswith("Z")


def test_sorting(api, member, seeded, issues_url):
    client = api(member)
    assert titles(client.get(issues_url, {"sort": "firstSeen"})) == ["AlphaError", "BetaError", "GammaError"]
    assert titles(client.get(issues_url, {"sort": "count"}))[:2] in (
        ["AlphaError", "BetaError"],
        ["BetaError", "AlphaError"],
    )
    assert titles(client.get(issues_url, {"sort": "users"})) == ["BetaError", "AlphaError", "GammaError"]
    assert client.get(issues_url, {"sort": "bogus"}).status_code == 400


def test_status_filter(api, member, seeded, issues_url):
    client = api(member)
    seeded["gamma"].status = IssueStatus.RESOLVED
    seeded["gamma"].save()
    seeded["alpha"].status = IssueStatus.IGNORED
    seeded["alpha"].save()
    assert titles(client.get(issues_url)) == ["BetaError"]
    assert titles(client.get(issues_url, {"status": "resolved"})) == ["GammaError"]
    assert titles(client.get(issues_url, {"status": "ignored"})) == ["AlphaError"]
    assert client.get(issues_url, {"status": "all"}).json()["total"] == 3
    assert client.get(issues_url, {"status": "nope"}).status_code == 400


def test_query_environment_release_level_filters(api, member, seeded, issues_url):
    client = api(member)
    assert titles(client.get(issues_url, {"query": "gamma"})) == ["GammaError"]
    staging = client.get(issues_url, {"environment": "staging"}).json()
    assert [r["title"].split(":")[0] for r in staging["results"]] == ["BetaError"]
    assert staging["results"][0]["count"] == 4  # counted over staging events only
    assert sum(staging["results"][0]["series24h"]) == 4
    assert titles(client.get(issues_url, {"release": "1.0"})) == ["AlphaError"]
    assert titles(client.get(issues_url, {"level": "warning"})) == ["GammaError"]
    assert titles(client.get(issues_url, {"environment": "production", "sort": "count"})) == [
        "AlphaError",
        "BetaError",
        "GammaError",
    ]


def test_short_id_query(api, member, seeded, issues_url, project):
    client = api(member)
    seeded["gamma"].status = IssueStatus.RESOLVED
    seeded["gamma"].save()
    response = client.get(issues_url, {"query": "backend-3"})
    assert titles(response) == ["GammaError"]  # short id lookup ignores the status filter
    assert response.json()["results"][0]["shortId"] == "BACKEND-3"
    assert client.get(issues_url, {"query": "BACKEND-Z"}).json()["total"] == 0


def test_pagination(api, member, project, issues_url):
    for i in range(7):
        process_event(project, ev(f"E{i}Error"))
    client = api(member)
    page1 = client.get(issues_url, {"limit": 3}).json()
    page3 = client.get(issues_url, {"limit": 3, "page": 3}).json()
    assert page1["total"] == 7 and page1["pages"] == 3 and len(page1["results"]) == 3
    assert page3["page"] == 3 and len(page3["results"]) == 1
    ids = {r["id"] for p in (1, 2, 3) for r in client.get(issues_url, {"limit": 3, "page": p}).json()["results"]}
    assert len(ids) == 7
    assert client.get(issues_url, {"limit": "x"}).status_code == 400


def test_bulk_status_update(api, member, seeded, issues_url, org):
    client = api(member)
    other_project = create_project(org, "Other", "python")
    foreign = Issue.objects.get(pk=process_event(other_project, ev("ForeignError")).issue_id)
    ids = [seeded["alpha"].pk, seeded["beta"].pk, foreign.pk]
    response = client.patch(issues_url, {"ids": ids, "status": "resolved"}, format="json")
    assert response.json() == {"updated": 2}
    seeded["alpha"].refresh_from_db()
    assert seeded["alpha"].status == "resolved" and seeded["alpha"].resolved_at is not None
    foreign.refresh_from_db()
    assert foreign.status == "unresolved"
    assert client.patch(issues_url, {"ids": ids, "status": "bad"}, format="json").status_code == 400


def test_issue_detail(api, member, seeded, issues_url):
    alpha = seeded["alpha"]
    response = api(member).get(f"{issues_url}/{alpha.pk}")
    assert response.status_code == 200
    data = response.json()
    assert data["firstRelease"] == "1.0" and data["lastRelease"] == "1.0"
    assert data["environments"] == [{"name": "production", "count": 5}]
    assert len(data["series14d"]) == 14 and sum(data["series14d"]) == 5
    assert data["count"] == 5 and data["userCount"] == 3
    tags = {t["key"]: t for t in data["tags"]}
    assert tags["environment"]["totalValues"] == 5
    assert tags["environment"]["topValues"] == [{"value": "production", "count": 5}]
    latest = Event.objects.filter(issue=alpha).order_by("-timestamp").first()
    oldest = Event.objects.filter(issue=alpha).order_by("timestamp").first()
    assert data["latestEventId"] == latest.event_id and data["oldestEventId"] == oldest.event_id


def test_issue_status_patch_and_delete(api, member, admin_user, pattern_admin, seeded, issues_url):
    beta = seeded["beta"]
    response = api(member).patch(f"{issues_url}/{beta.pk}", {"status": "ignored"}, format="json")
    assert response.status_code == 200 and response.json()["status"] == "ignored"
    assert api(member).delete(f"{issues_url}/{beta.pk}").status_code == 403
    # Deleting an issue deletes its events: reserved to Pattern (the data must stay verifiable).
    assert api(admin_user).delete(f"{issues_url}/{beta.pk}").status_code == 403
    assert api(pattern_admin).delete(f"{issues_url}/{beta.pk}").status_code == 204
    assert not Event.objects.filter(issue_id=beta.pk).exists()
    assert api(member).get(f"{issues_url}/{beta.pk}").status_code == 404


def test_issue_of_other_project_is_404(api, member, org, issues_url):
    other_project = create_project(org, "Other", "python")
    foreign = process_event(other_project, ev("ForeignError")).issue_id
    assert api(member).get(f"{issues_url}/{foreign}").status_code == 404


def test_events_list_and_detail_navigation(api, member, project, issues_url):
    base = timezone.now() - timedelta(hours=1)
    ids = []
    for i in range(4):
        raw = exception_event(
            user={"id": f"u{i}", "ip_address": "10.0.0.1"},
            timestamp=(base + timedelta(minutes=i)).timestamp(),
            request={"url": "https://x/y", "method": "post", "query_string": "a=1", "headers": {"Accept": "*/*"}},
            breadcrumbs=[{"category": "ui.click", "message": "button"}],
            contexts={"runtime": {"name": "CPython", "version": "3.13"}},
            tags={"tenant": "acme"},
            release="9.9",
            server_name="api-1",
            transaction="/orders",
            extra={"order": 1},
            sdk={"name": "sentry.python", "version": "2.72.0"},
        )
        raw["exception"]["values"][0]["stacktrace"]["frames"][-1].update(
            {"pre_context": ["a", "b"], "context_line": "boom()", "post_context": ["c"], "colno": 4, "vars": {"x": 1}}
        )
        ids.append(process_event(project, raw).event_id)
    issue_id = Issue.objects.get(project=project).pk
    client = api(member)

    listing = client.get(f"{issues_url}/{issue_id}/events", {"limit": 2}).json()
    assert listing["total"] == 4 and listing["pages"] == 2
    assert [r["eventId"] for r in listing["results"]] == [ids[3], ids[2]]
    assert listing["results"][0]["user"] == {"id": "u3", "ipAddress": "10.0.0.1"}
    assert set(listing["results"][0]) == {"eventId", "timestamp", "title", "level", "environment", "release", "user"}

    latest = client.get(f"{issues_url}/{issue_id}/events/latest").json()
    assert latest["eventId"] == ids[3] and latest["nextEventId"] is None and latest["previousEventId"] == ids[2]
    oldest = client.get(f"{issues_url}/{issue_id}/events/oldest").json()
    assert oldest["eventId"] == ids[0] and oldest["previousEventId"] is None and oldest["nextEventId"] == ids[1]
    middle = client.get(f"{issues_url}/{issue_id}/events/{ids[1]}").json()
    assert middle["previousEventId"] == ids[0] and middle["nextEventId"] == ids[2]

    assert set(middle) == {
        "eventId",
        "suggestions",
        "issueId",
        "timestamp",
        "receivedAt",
        "level",
        "platform",
        "environment",
        "release",
        "title",
        "message",
        "culprit",
        "tags",
        "user",
        "request",
        "contexts",
        "sdk",
        "extra",
        "fingerprint",
        "transaction",
        "serverName",
        "exception",
        "threads",
        "breadcrumbs",
        "previousEventId",
        "nextEventId",
    }
    assert middle["issueId"] == issue_id
    assert middle["release"] == "9.9" and middle["serverName"] == "api-1" and middle["transaction"] == "/orders"
    assert middle["culprit"] == "/orders"
    assert middle["fingerprint"] == ["{{ default }}"]
    assert ["tenant", "acme"] in middle["tags"]
    assert middle["request"]["method"] == "POST" and middle["request"]["queryString"] == "a=1"
    assert middle["contexts"]["runtime"]["name"] == "CPython"
    assert middle["breadcrumbs"][0]["category"] == "ui.click"
    frame = middle["exception"]["values"][0]["stacktrace"]["frames"][-1]
    assert frame == {
        "filename": "app/utils.py",
        "absPath": None,
        "module": "app.utils",
        "function": "helper",
        "lineno": 42,
        "colno": 4,
        "inApp": True,
        "contextLine": "boom()",
        "preContext": ["a", "b"],
        "postContext": ["c"],
        "vars": {"x": 1},
    }
    assert client.get(f"{issues_url}/{issue_id}/events/{'f' * 32}").status_code == 404


def test_project_list_counts_and_series(api, member, org, project, seeded):
    data = api(member).get(f"/api/orgs/{org.slug}/projects").json()
    assert len(data) == 1
    summary = data[0]
    assert summary["unresolvedCount"] == 3
    assert summary["events24h"] == 10  # gamma is 3 days old
    assert sum(summary["series24h"]) == 10 and len(summary["series24h"]) == 24


def test_environments_and_releases(api, member, org, project, seeded):
    client = api(member)
    base = f"/api/orgs/{org.slug}/projects/{project.slug}"
    assert client.get(f"{base}/environments").json() == ["production", "staging"]
    releases = client.get(f"{base}/releases").json()
    assert [r["version"] for r in releases] == ["2.0", "1.0"]
    assert releases[0]["eventCount"] == 5
    assert set(releases[0]) == {"version", "firstSeen", "lastSeen", "eventCount"}
