"""issues-workflow: search syntax parser and query semantics of `GET .../issues?query=`."""

import time
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from ingest.processing import process_event
from issues.models import Issue, IssueBookmark, IssueStatus, IssueSubscription
from issues.search import SearchError, Term, _parse_when, _wildcard_regex, parse_query, tokenize
from orgs.models import Membership, Role

from .conftest import exception_event

# --- parser -----------------------------------------------------------------------------------


def test_tokenize_terms_text_and_quotes():
    assert tokenize('is:unresolved  "connection reset" !browser:"Mobile Safari" boom') == [
        ("term", "is", "unresolved", False),
        ("text", None, "connection reset", False),
        ("term", "browser", "Mobile Safari", True),
        ("text", None, "boom", False),
    ]


def test_tokenize_escaped_quotes_and_empty_values():
    assert tokenize(r'message:"say \"hi\" \\ ok"') == [("term", "message", 'say "hi" \\ ok', False)]
    assert tokenize("TypeError: x") == [("empty", "TypeError", "", False), ("text", None, "x", False)]
    assert tokenize('""') == []


def test_unclosed_quote_is_an_error():
    with pytest.raises(SearchError, match="comillas sin cerrar"):
        parse_query('release:"1.0')
    with pytest.raises(SearchError, match="comillas sin cerrar"):
        parse_query('"open phrase')


def test_parse_known_keys_case_insensitive_and_tags():
    parsed = parse_query("IS:Resolved FirstSeen:-24h browser:Chrome Tenant:acme user.email:a@b.pe")
    assert parsed.terms == [
        Term("is", "resolved"),
        Term("firstseen", "-24h"),
        Term("tag", "Chrome", tag="browser"),
        Term("tag", "acme", tag="Tenant"),
        Term("user.email", "a@b.pe"),
    ]
    assert parsed.has_status


def test_parse_operators_and_negation():
    parsed = parse_query("!level:>=warning timesSeen:>10 !assigned:me lastSeen:<=2026-01-31")
    assert parsed.terms == [
        Term("level", "warning", ">=", True),
        Term("timesseen", "10", ">"),
        Term("assigned", "me", "=", True),
        Term("lastseen", "2026-01-31", "<="),
    ]
    assert not parsed.has_status


def test_operators_are_literal_for_non_comparable_keys():
    assert parse_query("release:>=1.0").terms == [Term("release", ">=1.0")]


def test_free_text_and_pasted_exception_title():
    parsed = parse_query("TypeError: cannot read")
    assert parsed.terms == []
    assert parsed.text == ["TypeError:", "cannot", "read"]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("is:open", "Valor desconocido para `is:`"),
        ("level:critical", "Nivel desconocido"),
        ("timesSeen:many", "timesSeen"),
        ("timesSeen:>", "Falta el valor"),
        ("is:", "Falta el valor de `is:`"),
        ("firstSeen:yesterday", "Fecha inválida"),
        ("lastSeen:>-24h", "sin operadores"),
        ("age:2026-01-01T10:00", "Usa >, >=, < o <="),
        ("x" * 1001, "demasiado larga"),
        (" ".join(f"k{i}:v" for i in range(31)), "Demasiados filtros"),
    ],
)
def test_parse_errors(query, message):
    with pytest.raises(SearchError, match=message):
        parse_query(query)


def test_level_warn_alias():
    assert parse_query("level:warn").terms == [Term("level", "warning")]


def test_parse_when():
    now = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
    assert _parse_when("-24h", "=", "age", now) == [("gte", now - timedelta(hours=24))]
    assert _parse_when("24h", "=", "age", now) == [("gte", now - timedelta(hours=24))]
    assert _parse_when("+7d", "=", "age", now) == [("lt", now - timedelta(days=7))]
    assert _parse_when("30m", "=", "age", now) == [("gte", now - timedelta(minutes=30))]
    assert _parse_when("2w", "=", "age", now) == [("gte", now - timedelta(weeks=2))]
    day, next_day = datetime(2026, 1, 31, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    assert _parse_when("2026-01-31", "=", "x", now) == [("gte", day), ("lt", next_day)]
    assert _parse_when("2026-01-31", ">", "x", now) == [("gte", next_day)]
    assert _parse_when("2026-01-31", ">=", "x", now) == [("gte", day)]
    assert _parse_when("2026-01-31", "<", "x", now) == [("lt", day)]
    assert _parse_when("2026-01-31", "<=", "x", now) == [("lt", next_day)]
    assert _parse_when("2026-01-31T10:30", ">", "x", now) == [("gt", datetime(2026, 1, 31, 10, 30, tzinfo=UTC))]
    assert _parse_when("2026-01-31T10:30:00-05:00", "<=", "x", now) == [
        ("lte", datetime(2026, 1, 31, 15, 30, tzinfo=UTC))
    ]


def test_wildcard_regex_escapes_metacharacters():
    assert _wildcard_regex("1.0.*") == r"^1\.0\..*$"
    assert _wildcard_regex("*(a|b)?") == r"^.*\(a\|b\)\?$"
    assert _wildcard_regex("plain") == "^plain$"


# --- query semantics --------------------------------------------------------------------------


def ev(exc_type, **extra):
    return exception_event(exc_type, f"{exc_type} happened", frames=[], **extra)


@pytest.fixture
def issues_url(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/issues"


@pytest.fixture
def corpus(project, member, admin_user):
    """Alpha (prod, Chrome, tenant acme, 5 events, assigned to member), Beta (staging, Firefox, release 2.0.1,
    warning), Gamma (3 days old, resolved, user ana), Delta (ignored, info, bookmarked+subscribed by member)."""
    now = time.time()

    def send(exc_type, n=1, **extra):
        result = None
        for i in range(n):
            extra.setdefault("timestamp", now - 60)
            result = process_event(project, ev(exc_type, **extra))
            extra["timestamp"] -= 1 + i
        return Issue.objects.get(pk=result.issue_id)

    alpha = send(
        "AlphaError",
        5,
        environment="production",
        release="1.0.0",
        tags={"browser": "Chrome", "tenant": "acme"},
        user={"id": "42", "email": "zoe@cliente.pe", "username": "zoe"},
    )
    beta = send(
        "BetaError",
        2,
        environment="staging",
        release="2.0.1",
        level="warning",
        tags={"browser": "Firefox", "tenant": "globex"},
        user={"id": "7", "email": "luis@cliente.pe"},
        transaction="/checkout",
    )
    gamma = send("GammaError", environment="production", timestamp=now - 3 * 86400, user={"username": "ana"})
    delta = send("DeltaError", environment="production", level="info", tags={"tenant": "acme-labs"})
    alpha.assigned_to = member
    alpha.save()
    beta.assigned_to = admin_user
    beta.save()
    Issue.objects.filter(pk=gamma.pk).update(status=IssueStatus.RESOLVED)
    Issue.objects.filter(pk=delta.pk).update(status=IssueStatus.IGNORED)
    IssueBookmark.objects.create(issue=delta, user=member)
    IssueSubscription.objects.create(issue=delta, user=member)
    IssueSubscription.objects.create(issue=beta, user=member, active=False)
    return {"alpha": alpha, "beta": beta, "gamma": gamma, "delta": delta}


def search(client, url, query, **params):
    response = client.get(url, {"query": query, "status": "all", **params})
    assert response.status_code == 200, response.content
    return sorted(r["title"].split(":")[0].replace("Error", "").lower() for r in response.json()["results"])


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("is:unresolved", ["alpha", "beta"]),
        ("is:resolved", ["gamma"]),
        ("is:ignored", ["delta"]),
        ("!is:unresolved", ["delta", "gamma"]),
        ("is:assigned", ["alpha", "beta"]),
        ("is:unassigned", ["delta", "gamma"]),
        ("!is:assigned", ["delta", "gamma"]),
        ("is:bookmarked", ["delta"]),
        ("is:subscribed", ["delta"]),  # beta's subscription is inactive (explicit unsubscribe)
        ("assigned:me", ["alpha"]),
        ("!assigned:me", ["beta", "delta", "gamma"]),
        ("assigned:none", ["delta", "gamma"]),
        ("assigned:admin@pattern.pe", ["beta"]),
        ("assigned:ADMIN@pattern.pe", ["beta"]),
        ("assigned:nobody@pattern.pe", []),
        ("level:error", ["alpha", "gamma"]),
        ("level:>=warning", ["alpha", "beta", "gamma"]),
        ("level:<warning", ["delta"]),
        ("level:<=warning", ["beta", "delta"]),
        ("!level:error", ["beta", "delta"]),
        ("environment:staging", ["beta"]),
        ("environment:prod*", ["alpha", "delta", "gamma"]),
        ("!environment:production", ["beta"]),
        ("release:2.0.*", ["beta"]),
        ("release:1.0.0", ["alpha"]),
        ("release:1.0.*", ["alpha"]),
        ("release:1*0", ["alpha"]),
        ("release:1.0", []),  # exact, no implicit prefix match
        ("user.email:zoe@cliente.pe", ["alpha"]),
        ("user.email:*@cliente.pe", ["alpha", "beta"]),
        ("user.id:7", ["beta"]),
        ("user.username:ana", ["gamma"]),
        ("!user.id:42", ["beta", "delta", "gamma"]),
        ("browser:Chrome", ["alpha"]),
        ("browser:chrome", []),  # tag values are case-sensitive
        ("tenant:acme", ["alpha"]),
        ("tenant:acme*", ["alpha", "delta"]),
        ("!tenant:acme*", ["beta", "gamma"]),
        ("transaction:/checkout", ["beta"]),
        ("level:warning browser:Firefox", ["beta"]),
        ("environment:production browser:Firefox", []),  # both on the same event
        ("timesSeen:>2", ["alpha"]),
        ("timesSeen:2", ["beta"]),
        ("timesSeen:<=2", ["beta", "delta", "gamma"]),
        ("!timesSeen:>2", ["beta", "delta", "gamma"]),
        ("firstSeen:-24h", ["alpha", "beta", "delta"]),
        ("age:-2d", ["alpha", "beta", "delta"]),
        ("age:+2d", ["gamma"]),
        ("lastSeen:-1h", ["alpha", "beta", "delta"]),
        ("lastSeen:+1d", ["gamma"]),
        ("beta", ["beta"]),
        ("BETAERROR happened", ["beta"]),
        ('"Gamma happened"', []),
        ('"GammaError: GammaError happened"', ["gamma"]),
        ("message:alpha*happened", ["alpha"]),
        ("al*ha", ["alpha"]),
        ("is:unresolved !assigned:me tenant:globex", ["beta"]),
        ("", ["alpha", "beta", "delta", "gamma"]),
    ],
)
def test_query_semantics(api, member, corpus, issues_url, query, expected):
    assert search(api(member), issues_url, query) == expected


def test_absolute_dates(api, member, corpus, issues_url):
    today = timezone.now().date().isoformat()
    client = api(member)
    assert search(client, issues_url, f"firstSeen:{today}") == ["alpha", "beta", "delta"]
    assert search(client, issues_url, f"firstSeen:<{today}") == ["gamma"]
    assert search(client, issues_url, f"lastSeen:>={today}") == ["alpha", "beta", "delta"]


def test_short_id_lookup(api, member, corpus, issues_url, project):
    client = api(member)
    gamma = corpus["gamma"]
    short = gamma.short_id_display
    # Alone: jumps to the issue whatever the status param says.
    response = client.get(issues_url, {"query": short.lower()})
    assert [r["id"] for r in response.json()["results"]] == [gamma.pk]
    # Combined with other terms it is just one more filter.
    assert search(client, issues_url, f"{short} is:resolved") == ["gamma"]
    assert search(client, issues_url, f"{short} is:unresolved") == []


def test_query_status_overrides_status_param_and_params_combine(api, member, corpus, issues_url):
    client = api(member)
    # Default status=unresolved, but the query asks for resolved ones.
    response = client.get(issues_url, {"query": "is:resolved"})
    assert [r["title"].split(":")[0] for r in response.json()["results"]] == ["GammaError"]
    # Non-status `is:` terms keep the status param.
    response = client.get(issues_url, {"query": "is:assigned"})
    assert response.json()["total"] == 2
    response = client.get(issues_url, {"query": "is:bookmarked"})  # delta is ignored -> hidden by status param
    assert response.json()["total"] == 0
    # Explicit params still work and AND with the query.
    assert search(client, issues_url, "is:assigned", environment="staging") == ["beta"]
    assert search(client, issues_url, "browser:Chrome", release="2.0.1") == []
    assert search(client, issues_url, "browser:Firefox", release="2.0.1") == ["beta"]
    assert search(client, issues_url, "is:assigned", level="warning") == ["beta"]


def test_invalid_query_returns_spanish_400(api, member, corpus, issues_url):
    response = api(member).get(issues_url, {"query": "is:nope"})
    assert response.status_code == 400
    assert "Valor desconocido" in response.json()["detail"]
    response = api(member).get(issues_url, {"query": 'release:"1.0'})
    assert response.status_code == 400
    assert response.json()["detail"] == "Hay comillas sin cerrar en la búsqueda."


def test_assigned_me_is_per_user(api, admin_user, corpus, issues_url):
    assert search(api(admin_user), issues_url, "assigned:me") == ["beta"]
    assert search(api(admin_user), issues_url, "is:bookmarked") == []


def test_list_rows_carry_workflow_fields(api, member, corpus, issues_url):
    rows = {r["title"].split(":")[0]: r for r in api(member).get(issues_url, {"status": "all"}).json()["results"]}
    assert rows["AlphaError"]["assignedTo"]["email"] == "member@pattern.pe"
    assert set(rows["AlphaError"]["assignedTo"]) == {"id", "email", "name", "picture"}
    assert rows["GammaError"]["assignedTo"] is None
    assert rows["DeltaError"]["isBookmarked"] is True and rows["DeltaError"]["isSubscribed"] is True
    assert rows["BetaError"]["isSubscribed"] is False
    assert rows["AlphaError"]["numComments"] == 0


def test_search_is_scoped_to_project(api, org, member, corpus, issues_url):
    from orgs.services import create_project

    other = create_project(org, "Other", "python")
    process_event(other, ev("AlphaError", tags={"browser": "Chrome"}))
    assert search(api(member), issues_url, "browser:Chrome") == ["alpha"]


def test_outsider_gets_404(api, outsider, corpus, issues_url):
    assert api(outsider).get(issues_url, {"query": "is:assigned"}).status_code == 404


def test_member_of_other_role_can_search(api, owner, corpus, issues_url, org):
    assert Membership.objects.get(user=owner, organization=org).role == Role.OWNER
    assert search(api(owner), issues_url, "assigned:member@pattern.pe") == ["alpha"]
