"""Integrations web API with GitHub / Jira mocked (`responses`): connect, repositories, code mappings,
external issues (create / link / refresh / unlink) and the HMAC-verified GitHub webhook."""

import base64
import hashlib
import hmac
import json
from datetime import timedelta

import pytest
import requests
import responses
from django.utils import timezone

from integrations.models import CodeMapping, ExternalIssue, Integration, Repository
from issues.models import Event

from .conftest import exception_event

GH = "https://api.github.com"
JIRA = "https://pattern.atlassian.net"
TOKEN = "github_pat_11AAAA_secret_token_value"


@pytest.fixture
def http():
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def org_url(org):
    return f"/api/orgs/{org.slug}"


@pytest.fixture
def github(org, owner):
    integration = Integration(
        organization=org, provider="github", name="GitHub · pattern", config={"login": "pattern", "auth": "pat"}
    )
    integration.secret = TOKEN
    integration.webhook_secret = "whsec"
    integration.save()
    return integration


@pytest.fixture
def repo(org, github, project):
    repository = Repository.objects.create(
        organization=org,
        integration=github,
        full_name="pattern/shop",
        url="https://github.com/pattern/shop",
        default_branch="main",
    )
    repository.projects.add(project)
    return repository


@pytest.fixture
def jira(org, owner):
    integration = Integration(
        organization=org,
        provider="jira",
        name="Jira · pattern.atlassian.net",
        config={"siteUrl": JIRA, "email": "bot@pattern.pe"},
    )
    integration.secret = "jira-api-token"
    integration.save()
    return integration


@pytest.fixture
def issue(send_event, project):
    frames = [
        {"filename": "apps/orders/views.py", "function": "checkout", "lineno": 10, "in_app": True},
        {"filename": "apps/orders/payment.py", "function": "charge", "lineno": 42, "in_app": True},
    ]
    event_id = send_event(exception_event("PaymentError", "card declined", frames=frames, environment="prod"))
    return Event.objects.get(event_id=event_id).issue


def issue_url(org, project, issue, suffix=""):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/external-issues{suffix}"


# --- connect ----------------------------------------------------------------------------------


def test_connect_github_validates_and_encrypts(api, owner, org_url, http):
    http.get(f"{GH}/user", json={"login": "pattern-bot", "name": "Pattern Bot"})
    response = api(owner).post(f"{org_url}/integrations/github", {"token": TOKEN}, format="json")
    assert response.status_code == 201, response.content
    data = response.json()
    assert data["name"] == "GitHub · pattern-bot"
    assert data["config"] == {"login": "pattern-bot", "auth": "pat"}
    assert len(data["webhookSecret"]) == 48 and data["webhookUrl"].endswith(str(Integration.objects.get().webhook_id))
    assert TOKEN not in response.content.decode()
    sent = http.calls[0].request
    assert sent.headers["Authorization"] == f"Bearer {TOKEN}"
    assert sent.headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert sent.req_kwargs["timeout"] == (5, 15)
    integration = Integration.objects.get()
    assert TOKEN not in integration.secret_encrypted and integration.secret == TOKEN

    # Reconnecting updates in place and does not reveal the webhook secret again.
    response = api(owner).post(f"{org_url}/integrations/github", {"token": TOKEN + "2"}, format="json")
    assert response.status_code == 200
    assert "webhookSecret" not in response.json()
    assert Integration.objects.get().secret == TOKEN + "2"


def test_connect_github_invalid_token(api, owner, org_url, http):
    http.get(f"{GH}/user", status=401, json={"message": "Bad credentials"})
    response = api(owner).post(f"{org_url}/integrations/github", {"token": "nope"}, format="json")
    assert response.status_code == 400
    assert "no son válidas" in response.json()["detail"]
    assert not Integration.objects.exists()


def test_connect_requires_admin(api, member, outsider, org_url, http):
    assert api(member).post(f"{org_url}/integrations/github", {"token": TOKEN}, format="json").status_code == 403
    assert api(outsider).post(f"{org_url}/integrations/github", {"token": TOKEN}, format="json").status_code == 404
    assert api().get(f"{org_url}/integrations").status_code == 401
    assert len(http.calls) == 0


def test_list_never_returns_secrets(api, owner, member, org_url, github, jira):
    for user in (owner, member):
        response = api(user).get(f"{org_url}/integrations")
        assert response.status_code == 200
        body = response.content.decode()
        assert TOKEN not in body and "jira-api-token" not in body and "whsec" not in body
        assert "secret" not in json.dumps([sorted(i) for i in response.json()]).lower().replace("haswebhooksecret", "")
    github_row = next(i for i in api(member).get(f"{org_url}/integrations").json() if i["provider"] == "github")
    assert "webhookUrl" not in github_row  # members do not see webhook configuration


def test_connect_jira(api, owner, org_url, http):
    http.get(f"{JIRA}/rest/api/3/myself", json={"accountId": "1", "displayName": "Bot"})
    response = api(owner).post(
        f"{org_url}/integrations/jira",
        {"siteUrl": "pattern.atlassian.net", "email": "Bot@Pattern.pe", "apiToken": "tok"},
        format="json",
    )
    assert response.status_code == 201, response.content
    assert response.json()["config"] == {"siteUrl": JIRA, "email": "bot@pattern.pe"}
    expected = "Basic " + base64.b64encode(b"Bot@Pattern.pe:tok").decode()
    assert http.calls[0].request.headers["Authorization"] == expected
    assert "tok" not in json.dumps(response.json()["config"])


def test_connect_jira_rejects_non_cloud_hosts(api, owner, org_url, http):
    for site in ("http://pattern.atlassian.net", "https://169.254.169.254", "https://intranet.local"):
        response = api(owner).post(
            f"{org_url}/integrations/jira", {"siteUrl": site, "email": "a@b.pe", "apiToken": "x"}, format="json"
        )
        assert response.status_code == 400, site
    assert len(http.calls) == 0


def test_delete_integration_keeps_links_disconnected(api, owner, member, org, project, org_url, github, issue):
    ExternalIssue.objects.create(issue=issue, integration=github, provider="github", key="pattern/shop#1", url="u")
    assert api(member).delete(f"{org_url}/integrations/{github.pk}").status_code == 403
    assert api(owner).delete(f"{org_url}/integrations/{github.pk}").status_code == 204
    links = api(member).get(issue_url(org, project, issue)).json()
    assert links[0]["connected"] is False


def test_regenerate_webhook_secret(api, owner, member, org_url, github):
    assert api(member).post(f"{org_url}/integrations/{github.pk}/webhook-secret").status_code == 403
    response = api(owner).post(f"{org_url}/integrations/{github.pk}/webhook-secret")
    secret = response.json()["webhookSecret"]
    github.refresh_from_db()
    assert github.webhook_secret == secret != "whsec"


# --- repositories & code mappings -------------------------------------------------------------


def test_remote_repos_and_add_repository(api, owner, org_url, github, http):
    http.get(
        f"{GH}/user/repos",
        json=[
            {"full_name": "pattern/shop", "id": 1, "html_url": "https://github.com/pattern/shop", "private": True},
            {"full_name": "pattern/api", "id": 2, "default_branch": "develop"},
        ],
    )
    response = api(owner).get(f"{org_url}/integrations/github/repos", {"query": "SHOP"})
    assert [r["fullName"] for r in response.json()] == ["pattern/shop"]

    http.get(
        f"{GH}/repos/pattern/api",
        json={
            "full_name": "pattern/api",
            "id": 2,
            "html_url": "https://github.com/pattern/api",
            "default_branch": "dev",
        },
    )
    response = api(owner).post(f"{org_url}/repositories", {"fullName": "pattern/api"}, format="json")
    assert response.status_code == 201
    assert response.json()["defaultBranch"] == "dev"
    assert api(owner).post(f"{org_url}/repositories", {"fullName": "pattern/api"}, format="json").status_code == 409
    assert api(owner).post(f"{org_url}/repositories", {"fullName": "../etc"}, format="json").status_code == 400


def test_repository_requires_github_connected(api, owner, org_url):
    response = api(owner).post(f"{org_url}/repositories", {"fullName": "pattern/api"}, format="json")
    assert response.status_code == 400
    assert "GitHub no está conectado" in response.json()["detail"]


def test_code_mappings_crud_and_resolve(api, owner, member, org, project, repo):
    base = f"/api/orgs/{org.slug}/projects/{project.slug}/code-mappings"
    body = {"repositoryId": repo.pk, "stackRoot": "apps/", "sourceRoot": "/backend/apps/", "branch": ""}
    assert api(member).post(base, body, format="json").status_code == 403
    response = api(owner).post(base, body, format="json")
    assert response.status_code == 201, response.content
    mapping = response.json()
    assert (mapping["sourceRoot"], mapping["branch"]) == ("backend/apps", "main")
    assert api(owner).post(base, body, format="json").status_code == 409
    bad = {**body, "stackRoot": "x/", "sourceRoot": "../secrets"}
    assert api(owner).post(base, bad, format="json").status_code == 400
    assert api(owner).post(base, {**body, "stackRoot": "y/", "branch": "a b"}, format="json").status_code == 400

    assert [m["id"] for m in api(member).get(base).json()] == [mapping["id"]]
    response = api(member).post(
        f"{base}/resolve",
        {
            "frames": [
                {"filename": "apps/orders/views.py", "lineno": 10, "inApp": True},
                {"filename": "site-packages/django/core.py", "lineno": 1, "inApp": False},
                "basura",
            ]
        },
        format="json",
    )
    links = response.json()["links"]
    assert links[0]["url"] == "https://github.com/pattern/shop/blob/main/backend/apps/orders/views.py#L10"
    assert links[1:] == [None, None]

    updated = api(owner).put(f"{base}/{mapping['id']}", {**body, "branch": "release/1"}, format="json").json()
    assert updated["branch"] == "release/1"
    assert api(owner).delete(f"{base}/{mapping['id']}").status_code == 204
    assert not CodeMapping.objects.exists()


def test_project_repository_link_unlink(api, owner, member, org, project, repo):
    base = f"/api/orgs/{org.slug}/projects/{project.slug}/repositories"
    assert [r["fullName"] for r in api(member).get(base).json()] == ["pattern/shop"]
    CodeMapping.objects.create(project=project, repository=repo, branch="main")
    assert api(member).delete(f"{base}/{repo.pk}").status_code == 403
    assert api(owner).delete(f"{base}/{repo.pk}").status_code == 204
    assert api(member).get(base).json() == [] and not CodeMapping.objects.exists()
    assert api(owner).post(base, {"repositoryId": repo.pk}, format="json").status_code == 201


# --- external issues: GitHub ------------------------------------------------------------------


def test_create_github_issue_with_prefilled_body(api, member, org, project, repo, issue, http):
    CodeMapping.objects.create(project=project, repository=repo, stack_root="apps/", source_root="src", branch="main")
    prefill = api(member).get(issue_url(org, project, issue, "/prefill"), {"provider": "github"}).json()
    assert prefill["title"] == "PaymentError: card declined"
    assert f"/issues/{issue.pk}" in prefill["body"]
    assert "https://github.com/pattern/shop/blob/main/src/orders/payment.py#L42" in prefill["body"]
    assert prefill["body"].index("payment.py") < prefill["body"].index("views.py")  # newest frame first

    http.post(
        f"{GH}/repos/pattern/shop/issues",
        status=201,
        json={
            "number": 12,
            "title": "PaymentError",
            "state": "open",
            "html_url": "https://github.com/pattern/shop/issues/12",
        },
    )
    response = api(member).post(
        issue_url(org, project, issue),
        {
            "provider": "github",
            "action": "create",
            "repositoryId": repo.pk,
            "title": "PaymentError",
            "body": prefill["body"],
            "labels": ["bug"],
            "assignee": "ana",
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    link = response.json()
    assert (link["key"], link["status"], link["closed"]) == ("pattern/shop#12", "open", False)
    sent = json.loads(http.calls[-1].request.body)
    assert sent == {"title": "PaymentError", "body": prefill["body"], "labels": ["bug"], "assignees": ["ana"]}
    assert ExternalIssue.objects.get().created_by.email == "member@pattern.pe"


def test_link_existing_github_issue(api, member, org, project, repo, issue, http):
    http.get(
        f"{GH}/repos/pattern/shop/issues/5",
        json={"number": 5, "title": "Viejo", "state": "closed", "html_url": "https://github.com/pattern/shop/issues/5"},
    )
    body = {"provider": "github", "action": "link", "reference": "https://github.com/pattern/shop/issues/5"}
    response = api(member).post(issue_url(org, project, issue), body, format="json")
    assert response.status_code == 201
    assert response.json()["closed"] is True
    assert api(member).post(issue_url(org, project, issue), body, format="json").status_code == 409

    http.get(f"{GH}/repos/pattern/shop/issues/6", json={"number": 6, "pull_request": {}, "state": "open"})
    body = {"provider": "github", "action": "link", "reference": "#6", "repositoryId": repo.pk}
    assert api(member).post(issue_url(org, project, issue), body, format="json").status_code == 400
    bad = {"provider": "github", "action": "link", "reference": "no-es-ref"}
    assert api(member).post(issue_url(org, project, issue), bad, format="json").status_code == 400


def test_github_failures_are_reported(api, member, org, project, repo, issue, http, github):
    body = {"provider": "github", "action": "create", "repositoryId": repo.pk, "title": "x", "body": "y"}
    http.post(f"{GH}/repos/pattern/shop/issues", status=500)
    response = api(member).post(issue_url(org, project, issue), body, format="json")
    assert response.status_code == 502
    http.replace(responses.POST, f"{GH}/repos/pattern/shop/issues", body=requests.ConnectTimeout())
    response = api(member).post(issue_url(org, project, issue), body, format="json")
    assert response.status_code == 502 and "a tiempo" in response.json()["detail"]
    http.replace(responses.POST, f"{GH}/repos/pattern/shop/issues", status=401, json={"message": "Bad credentials"})
    assert api(member).post(issue_url(org, project, issue), body, format="json").status_code == 502
    github.refresh_from_db()
    assert github.status == "error" and "credenciales" in github.last_error
    http.replace(
        responses.POST,
        f"{GH}/repos/pattern/shop/issues",
        status=422,
        json={"message": "Validation Failed", "errors": [{"field": "assignees", "code": "invalid"}]},
    )
    response = api(member).post(issue_url(org, project, issue), body, format="json")
    assert response.status_code == 400 and "assignees invalid" in response.json()["detail"]
    assert not ExternalIssue.objects.exists()


def test_not_connected_and_permissions(api, member, outsider, org, project, issue):
    body = {"provider": "jira", "action": "link", "reference": "OPS-1"}
    response = api(member).post(issue_url(org, project, issue), body, format="json")
    assert response.status_code == 400 and "Jira no está conectado" in response.json()["detail"]
    assert api(outsider).get(issue_url(org, project, issue)).status_code == 404
    assert api().get(issue_url(org, project, issue)).status_code == 401


def test_repository_meta(api, member, org, repo, http):
    http.get(f"{GH}/repos/pattern/shop/labels", json=[{"name": "bug"}, {"name": "p1"}])
    http.get(f"{GH}/repos/pattern/shop/assignees", json=[{"login": "ana"}])
    data = api(member).get(f"/api/orgs/{org.slug}/repositories/{repo.pk}/meta").json()
    assert data == {"labels": ["bug", "p1"], "assignees": ["ana"]}


# --- external issues: Jira --------------------------------------------------------------------


def test_create_jira_issue_with_adf(api, member, org, project, jira, issue, http):
    http.get(f"{JIRA}/rest/api/3/project/search", json={"values": [{"id": "1", "key": "OPS", "name": "Operaciones"}]})
    http.get(
        f"{JIRA}/rest/api/3/project/OPS",
        json={"issueTypes": [{"id": "10001", "name": "Bug"}, {"id": "10002", "name": "Sub", "subtask": True}]},
    )
    assert api(member).get(f"/api/orgs/{org.slug}/integrations/jira/projects").json()[0]["key"] == "OPS"
    types = api(member).get(f"/api/orgs/{org.slug}/integrations/jira/projects/OPS/issue-types").json()
    assert types == [{"id": "10001", "name": "Bug", "subtask": False}]

    http.post(f"{JIRA}/rest/api/3/issue", status=201, json={"id": "100", "key": "OPS-7"})
    http.get(
        f"{JIRA}/rest/api/3/issue/OPS-7",
        json={
            "id": "100",
            "key": "OPS-7",
            "fields": {"summary": "PaymentError", "status": {"name": "Por hacer", "statusCategory": {"key": "new"}}},
        },
    )
    response = api(member).post(
        issue_url(org, project, issue),
        {"provider": "jira", "action": "create", "projectKey": "ops", "issueTypeId": "10001", "title": "PaymentError"},
        format="json",
    )
    assert response.status_code == 201, response.content
    link = response.json()
    assert (link["key"], link["status"], link["url"]) == ("OPS-7", "Por hacer", f"{JIRA}/browse/OPS-7")
    create_call = next(c for c in http.calls if c.request.method == "POST")
    fields = json.loads(create_call.request.body)["fields"]
    assert fields["project"] == {"key": "OPS"} and fields["issuetype"] == {"id": "10001"}
    assert fields["description"]["type"] == "doc"
    kinds = [node["type"] for node in fields["description"]["content"]]
    assert "codeBlock" in kinds  # stack excerpt


def test_link_jira_and_refresh_status(api, member, org, project, jira, issue, http):
    detail = {"id": "9", "key": "OPS-9", "fields": {"summary": "S", "status": {"name": "En curso"}}}
    http.get(f"{JIRA}/rest/api/3/issue/OPS-9", json=detail)
    body = {"provider": "jira", "action": "link", "reference": f"{JIRA}/browse/OPS-9"}
    assert api(member).post(issue_url(org, project, issue), body, format="json").status_code == 201
    calls = len(http.calls)

    # Fresh status: served from the cache.
    api(member).get(issue_url(org, project, issue), {"refresh": "1"})
    assert len(http.calls) == calls

    ExternalIssue.objects.update(status_checked_at=timezone.now() - timedelta(minutes=10))
    done = {
        "id": "9",
        "key": "OPS-9",
        "fields": {"summary": "S", "status": {"name": "Hecho", "statusCategory": {"key": "done"}}},
    }
    http.replace(responses.GET, f"{JIRA}/rest/api/3/issue/OPS-9", json=done)
    links = api(member).get(issue_url(org, project, issue), {"refresh": "1"}).json()
    assert (links[0]["status"], links[0]["closed"]) == ("Hecho", True)

    # Upstream failure keeps the cached status.
    ExternalIssue.objects.update(status_checked_at=timezone.now() - timedelta(minutes=10))
    http.replace(responses.GET, f"{JIRA}/rest/api/3/issue/OPS-9", status=503)
    links = api(member).get(issue_url(org, project, issue), {"refresh": "1"}).json()
    assert links[0]["status"] == "Hecho"


def test_unlink(api, member, outsider, org, project, issue, github):
    link = ExternalIssue.objects.create(issue=issue, integration=github, provider="github", key="pattern/x#1", url="u")
    assert api(member).delete(issue_url(org, project, issue, f"/{link.pk}")).status_code == 204
    assert api(member).delete(issue_url(org, project, issue, f"/{link.pk}")).status_code == 404


# --- GitHub webhook ---------------------------------------------------------------------------


def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_closes_link(client, github, issue):
    link = ExternalIssue.objects.create(
        issue=issue,
        integration=github,
        provider="github",
        key="pattern/shop#12",
        repo="pattern/shop",
        external_id="12",
        url="u",
        status="open",
    )
    payload = {
        "action": "closed",
        "issue": {"number": 12, "state": "closed", "title": "Arreglado"},
        "repository": {"full_name": "Pattern/Shop"},
    }
    body = json.dumps(payload).encode()
    url = f"/api/integrations/github/webhook/{github.webhook_id}"
    headers = {"HTTP_X_GITHUB_EVENT": "issues", "HTTP_X_HUB_SIGNATURE_256": _sign("whsec", body)}
    response = client.post(url, data=body, content_type="application/json", **headers)
    assert response.status_code == 200 and response.json() == {"updated": 1}
    link.refresh_from_db()
    assert (link.closed, link.status, link.title) == (True, "closed", "Arreglado")


def test_webhook_rejects_bad_signatures(client, github):
    url = f"/api/integrations/github/webhook/{github.webhook_id}"
    body = b'{"zen": "ok"}'
    for signature in ("", "sha256=deadbeef", _sign("otro", body), _sign("whsec", body + b" ")):
        response = client.post(
            url,
            data=body,
            content_type="application/json",
            HTTP_X_GITHUB_EVENT="ping",
            HTTP_X_HUB_SIGNATURE_256=signature,
        )
        assert response.status_code == 401
    ok = client.post(
        url,
        data=body,
        content_type="application/json",
        HTTP_X_GITHUB_EVENT="ping",
        HTTP_X_HUB_SIGNATURE_256=_sign("whsec", body),
    )
    assert ok.status_code == 200
    push = client.post(
        url,
        data=body,
        content_type="application/json",
        HTTP_X_GITHUB_EVENT="push",
        HTTP_X_HUB_SIGNATURE_256=_sign("whsec", body),
    )
    assert push.status_code == 202
    assert (
        client.post(
            "/api/integrations/github/webhook/00000000-0000-0000-0000-000000000000",
            data=body,
            content_type="application/json",
        ).status_code
        == 404
    )
    assert client.get(url).status_code == 405
