"""issues-workflow: saved searches (private / org-wide), pinned search, recent searches and tag autocomplete."""

import pytest

from ingest.processing import process_event
from issues.models import PinnedSearch, RecentSearch, SavedSearch
from issues.workflow_views import KEEP_RECENT, MAX_RECENT
from orgs.models import Membership
from orgs.services import create_project

from .conftest import exception_event


@pytest.fixture
def base(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}"


@pytest.fixture
def colleague(org, make_user):
    user = make_user("colega@pattern.pe", "Cole Ga")
    Membership.objects.create(organization=org, user=user, role="member")
    return user


def test_private_saved_search_lifecycle(api, member, colleague, base):
    client = api(member)
    response = client.post(
        f"{base}/saved-searches", {"name": " Mis errores ", "query": "is:unresolved assigned:me"}, format="json"
    )
    assert response.status_code == 201, response.content
    search = response.json()
    assert search["name"] == "Mis errores" and search["visibility"] == "owner" and search["sort"] == "lastSeen"
    assert search["isOwn"] and search["canEdit"] and not search["allProjects"]
    assert search["owner"]["email"] == member.email
    assert [s["id"] for s in client.get(f"{base}/saved-searches").json()] == [search["id"]]
    # Private: invisible to others (404 for them).
    assert api(colleague).get(f"{base}/saved-searches").json() == []
    assert api(colleague).delete(f"{base}/saved-searches/{search['id']}").status_code == 404
    response = client.patch(f"{base}/saved-searches/{search['id']}", {"sort": "count", "name": "Top"}, format="json")
    assert response.json()["sort"] == "count" and response.json()["name"] == "Top"
    assert client.delete(f"{base}/saved-searches/{search['id']}").status_code == 204
    assert not SavedSearch.objects.exists()


def test_org_wide_saved_searches_need_admin(api, member, admin_user, colleague, base):
    response = api(member).post(
        f"{base}/saved-searches", {"name": "Todos", "query": "", "visibility": "organization"}, format="json"
    )
    assert response.status_code == 403
    response = api(admin_user).post(
        f"{base}/saved-searches",
        {"name": "Críticos", "query": "level:fatal", "visibility": "organization", "allProjects": True},
        format="json",
    )
    assert response.status_code == 201
    shared = response.json()
    assert shared["allProjects"] is True
    rows = api(member).get(f"{base}/saved-searches").json()
    assert [(r["name"], r["canEdit"], r["isOwn"]) for r in rows] == [("Críticos", False, False)]
    assert api(member).patch(f"{base}/saved-searches/{shared['id']}", {"name": "x"}, format="json").status_code == 403
    assert api(member).delete(f"{base}/saved-searches/{shared['id']}").status_code == 403
    # A member cannot promote their private search to org-wide.
    mine = api(member).post(f"{base}/saved-searches", {"name": "Mía", "query": "x"}, format="json").json()
    response = api(member).patch(f"{base}/saved-searches/{mine['id']}", {"visibility": "organization"}, format="json")
    assert response.status_code == 403
    # Any admin (not only the author) manages org-wide searches.
    assert api(colleague).get(f"{base}/saved-searches").json()[0]["name"] == "Críticos"


def test_saved_search_project_scope(api, admin_user, org, base):
    other = create_project(org, "Frontend", "react")
    client = api(admin_user)
    client.post(f"{base}/saved-searches", {"name": "Solo backend", "query": ""}, format="json")
    client.post(f"{base}/saved-searches", {"name": "Global", "query": "", "allProjects": True}, format="json")
    other_base = f"/api/orgs/{org.slug}/projects/{other.slug}"
    assert [s["name"] for s in client.get(f"{other_base}/saved-searches").json()] == ["Global"]
    assert [s["name"] for s in client.get(f"{base}/saved-searches").json()] == ["Global", "Solo backend"]


def test_saved_search_validation(api, member, base):
    client = api(member)
    response = client.post(f"{base}/saved-searches", {"name": "Mala", "query": "is:nope"}, format="json")
    assert response.status_code == 400 and "Valor desconocido" in response.json()["detail"]
    assert client.post(f"{base}/saved-searches", {"name": "  ", "query": ""}, format="json").status_code == 400
    response = client.post(f"{base}/saved-searches", {"name": "x", "query": "", "sort": "bogus"}, format="json")
    assert response.status_code == 400


def test_pinned_search(api, member, colleague, base):
    client = api(member)
    assert client.get(f"{base}/pinned-search").json() == {"pinned": None}
    response = client.put(f"{base}/pinned-search", {"query": "assigned:me", "sort": "count"}, format="json")
    assert response.json() == {"pinned": {"query": "assigned:me", "sort": "count"}}
    client.put(f"{base}/pinned-search", {"query": "is:bookmarked"}, format="json")
    assert client.get(f"{base}/pinned-search").json() == {"pinned": {"query": "is:bookmarked", "sort": "lastSeen"}}
    assert PinnedSearch.objects.count() == 1
    assert api(colleague).get(f"{base}/pinned-search").json() == {"pinned": None}
    assert client.put(f"{base}/pinned-search", {"query": 'x:"'}, format="json").status_code == 400
    assert client.delete(f"{base}/pinned-search").status_code == 204
    assert client.get(f"{base}/pinned-search").json() == {"pinned": None}


def test_recent_searches(api, member, colleague, base):
    client = api(member)
    for i in range(KEEP_RECENT + 5):
        assert client.post(f"{base}/recent-searches", {"query": f"q{i}"}, format="json").status_code == 201
    client.post(f"{base}/recent-searches", {"query": "  q3  "}, format="json")  # re-used: moves to the top
    rows = client.get(f"{base}/recent-searches").json()
    assert len(rows) == MAX_RECENT
    assert [r["query"] for r in rows[:3]] == ["q3", f"q{KEEP_RECENT + 4}", f"q{KEEP_RECENT + 3}"]
    assert RecentSearch.objects.filter(user=member).count() == KEEP_RECENT
    assert api(colleague).get(f"{base}/recent-searches").json() == []
    for bad in ({"query": ""}, {}, {"query": 5}, {"query": "x" * 1001}):
        assert client.post(f"{base}/recent-searches", bad, format="json").status_code == 400
    assert client.delete(f"{base}/recent-searches").status_code == 204
    assert client.get(f"{base}/recent-searches").json() == []


def test_search_tags_for_autocomplete(api, member, project, base):
    process_event(project, exception_event(tags={"tenant": "acme"}, environment="prod"))
    process_event(project, exception_event(tags={"tenant": "globex"}, environment="prod"))
    process_event(project, exception_event(tags={"tenant": "acme"}, environment="staging"))
    rows = {r["key"]: r for r in api(member).get(f"{base}/search-tags").json()}
    assert rows["tenant"] == {"key": "tenant", "count": 3, "values": ["acme", "globex"]}
    assert rows["environment"]["values"] == ["prod", "staging"]


@pytest.mark.parametrize("path", ["saved-searches", "pinned-search", "recent-searches", "search-tags"])
def test_search_endpoints_hide_from_outsiders(api, outsider, base, path):
    assert api(outsider).get(f"{base}/{path}").status_code == 404
    assert api().get(f"{base}/{path}").status_code == 401
