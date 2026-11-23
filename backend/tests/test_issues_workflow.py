"""issues-workflow: assignment, comments, activity log, bookmarks, subscriptions, workflow emails, permissions."""

from datetime import timedelta

import pytest
from django.core import mail as django_mail
from django.utils import timezone

from ingest.processing import process_event
from issues import mail as issue_mail
from issues.models import (
    Activity,
    ActivityKind,
    Issue,
    IssueBookmark,
    IssueMail,
    IssueStatus,
    IssueSubscription,
    MailStatus,
    PinnedSearch,
    SavedSearch,
)
from orgs.models import Membership
from warden import periodic

from .conftest import exception_event


@pytest.fixture
def issue(project):
    return Issue.objects.get(pk=process_event(project, exception_event()).issue_id)


@pytest.fixture
def other_issue(project):
    return Issue.objects.get(pk=process_event(project, exception_event("KeyError", "x", frames=[])).issue_id)


@pytest.fixture
def url(org, project):
    base = f"/api/orgs/{org.slug}/projects/{project.slug}/issues"

    def _url(issue=None, suffix=""):
        return f"{base}/{issue.pk}{suffix}" if issue is not None else f"{base}{suffix}"

    return _url


def kinds(issue):
    return list(Activity.objects.filter(issue=issue).order_by("created_at", "id").values_list("kind", flat=True))


# --- assignment -------------------------------------------------------------------------------


def test_assign_by_id_and_email_records_activity_subscribes_and_emails(
    api, member, admin_user, issue, url, django_capture_on_commit_callbacks
):
    client = api(admin_user)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.patch(url(issue), {"assignedTo": member.pk}, format="json")
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["assignedTo"] == {"id": member.pk, "email": member.email, "name": member.name, "picture": ""}
    issue.refresh_from_db()
    assert issue.assigned_to == member
    assert IssueSubscription.objects.get(issue=issue, user=member).reason == "assigned"
    activity = Activity.objects.get(issue=issue, kind=ActivityKind.ASSIGNED)
    assert activity.user == admin_user and activity.data["assignee"]["email"] == member.email
    # Email to the assignee, sent right after commit.
    assert len(django_mail.outbox) == 1
    email = django_mail.outbox[0]
    assert email.to == [member.email]
    assert email.subject.startswith("[Warden] Backend · Te asignaron BACKEND-1")
    assert "Ada Admin te asignó este issue." in email.body
    assert f"https://warden.example.com/{issue.project.organization.slug}/backend/issues/{issue.pk}" in email.body
    assert IssueMail.objects.get().status == MailStatus.SENT

    # Same assignee again: no-op. By email: re-assign to admin.
    with django_capture_on_commit_callbacks(execute=True):
        assert client.patch(url(issue), {"assignedTo": member.pk}, format="json").status_code == 200
        response = client.patch(url(issue), {"assignedTo": "ADMIN@pattern.pe"}, format="json")
    assert response.json()["assignedTo"]["id"] == admin_user.pk
    assert len(django_mail.outbox) == 1  # self-assignment does not email
    with django_capture_on_commit_callbacks(execute=True):
        response = client.patch(url(issue), {"assignedTo": None}, format="json")
    assert response.json()["assignedTo"] is None
    assert kinds(issue) == ["assigned", "assigned", "unassigned"]


def test_assign_rejects_non_members_and_bad_values(api, member, outsider, issue, url):
    client = api(member)
    for value in (outsider.pk, "outsider@pattern.pe", 999999, True, {"id": 1}):
        response = client.patch(url(issue), {"assignedTo": value}, format="json")
        assert response.status_code == 400, value
    assert client.patch(url(issue), {}, format="json").status_code == 400


def test_bulk_assign_and_status(api, member, admin_user, issue, other_issue, url, django_capture_on_commit_callbacks):
    client = api(member)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.patch(
            url(), {"ids": [issue.pk, other_issue.pk], "assignedTo": admin_user.pk, "status": "resolved"}, format="json"
        )
    assert response.json() == {"updated": 2}
    for i in (issue, other_issue):
        i.refresh_from_db()
        assert i.assigned_to == admin_user and i.status == IssueStatus.RESOLVED
        assert set(kinds(i)) >= {"assigned", "set_resolved"}
    assert len(django_mail.outbox) == 2
    assert {tuple(m.to) for m in django_mail.outbox} == {(admin_user.email,)}


def test_status_changes_are_logged_only_when_they_change(api, member, issue, other_issue, url):
    client = api(member)
    assert client.patch(url(issue), {"status": "resolved"}, format="json").status_code == 200
    assert client.patch(url(issue), {"status": "resolved"}, format="json").status_code == 200
    client.patch(url(), {"ids": [issue.pk, other_issue.pk], "status": "ignored"}, format="json")
    client.patch(url(), {"ids": [issue.pk], "status": "unresolved"}, format="json")
    assert kinds(issue) == ["set_resolved", "set_ignored", "set_unresolved"]
    assert kinds(other_issue) == ["set_ignored"]
    assert Activity.objects.filter(issue=issue).first().user == member


# --- ingestion activity -----------------------------------------------------------------------


def test_ingestion_records_first_seen_and_regression_and_emails_subscribers(
    project, member, admin_user, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        issue = Issue.objects.get(pk=process_event(project, exception_event()).issue_id)
        process_event(project, exception_event())  # existing: nothing logged
    assert kinds(issue) == ["first_seen"]
    IssueSubscription.objects.create(issue=issue, user=member)
    IssueSubscription.objects.create(issue=issue, user=admin_user, active=False)
    Issue.objects.filter(pk=issue.pk).update(status=IssueStatus.RESOLVED)
    with django_capture_on_commit_callbacks(execute=True):
        process_event(project, exception_event(release="2.0", environment="prod"))
    assert kinds(issue) == ["first_seen", "regression"]
    # Regression emails are left to the worker (never block ingestion on SMTP).
    assert django_mail.outbox == []
    queued = IssueMail.objects.get(kind="regression")
    assert queued.to == [member.email] and "Release: 2.0" in queued.text
    IssueMail.objects.update(created_at=timezone.now() - timedelta(minutes=1))
    assert issue_mail.send_pending() == 1
    assert django_mail.outbox[0].subject.startswith("[Warden] Backend · Regresión de BACKEND-1")


def test_ingestion_hook_is_registered():
    from ingest import hooks
    from issues.workflow import on_event_stored

    assert on_event_stored in hooks._event_stored
    assert "issues.send_mail" in {job.name for job in periodic.jobs()}


# --- comments ---------------------------------------------------------------------------------


def test_comment_crud_and_timeline(api, member, admin_user, issue, url, django_capture_on_commit_callbacks):
    IssueSubscription.objects.create(issue=issue, user=admin_user)
    client = api(member)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(issue, "/comments"), {"text": "  Mira `foo()` en\r\nhttps://x.pe  "}, format="json")
    assert response.status_code == 201, response.content
    comment = response.json()
    assert comment["kind"] == "note" and comment["data"] == {"text": "Mira `foo()` en\nhttps://x.pe"}
    assert comment["user"]["id"] == member.pk and comment["editedAt"] is None
    # The author is auto-subscribed; other subscribers get an email (not the author).
    assert IssueSubscription.objects.get(issue=issue, user=member).reason == "commented"
    assert [m.to for m in django_mail.outbox] == [[admin_user.email]]
    assert "Max Member comentó:" in django_mail.outbox[0].body

    response = client.patch(url(issue, f"/comments/{comment['id']}"), {"text": "editado"}, format="json")
    assert response.status_code == 200
    assert response.json()["data"]["text"] == "editado" and response.json()["editedAt"]

    timeline = client.get(url(issue, "/activity")).json()
    assert timeline["total"] == 1 and timeline["results"][0]["data"]["text"] == "editado"
    detail = client.get(url(issue)).json()
    assert detail["numComments"] == 1 and detail["isSubscribed"] is True

    assert client.delete(url(issue, f"/comments/{comment['id']}")).status_code == 204
    assert not Activity.objects.filter(kind=ActivityKind.NOTE).exists()


def test_comment_validation(api, member, issue, url):
    client = api(member)
    for body in ({"text": "   "}, {}, {"text": "x" * 5001}):
        assert client.post(url(issue, "/comments"), body, format="json").status_code == 400
    response = client.post(url(issue, "/comments"), {"text": ""}, format="json")
    assert response.json()["detail"] == "El comentario no puede estar vacío."


def test_explicit_unsubscribe_survives_commenting(api, member, issue, url):
    client = api(member)
    client.patch(url(issue), {"isSubscribed": False}, format="json")
    client.post(url(issue, "/comments"), {"text": "hola"}, format="json")
    assert IssueSubscription.objects.get(issue=issue, user=member).active is False


def test_comment_permissions(api, member, admin_user, owner, make_user, org, issue, url):
    other = make_user("other@pattern.pe", "Otra Persona")
    Membership.objects.create(organization=org, user=other, role="member")
    comment = api(member).post(url(issue, "/comments"), {"text": "mío"}, format="json").json()
    path = url(issue, f"/comments/{comment['id']}")
    # Another member: cannot edit or delete.
    assert api(other).patch(path, {"text": "x"}, format="json").status_code == 403
    assert api(other).delete(path).status_code == 403
    # Admins cannot edit someone else's comment but can delete it.
    assert api(admin_user).patch(path, {"text": "x"}, format="json").status_code == 403
    assert api(admin_user).delete(path).status_code == 204
    comment = api(member).post(url(issue, "/comments"), {"text": "otro"}, format="json").json()
    assert api(owner).delete(url(issue, f"/comments/{comment['id']}")).status_code == 204
    # Only notes can be addressed as comments.
    activity = Activity.objects.create(issue=issue, kind=ActivityKind.SET_RESOLVED, user=member)
    assert api(member).delete(url(issue, f"/comments/{activity.pk}")).status_code == 404


def test_comment_on_issue_of_other_project_is_404(api, member, org, url):
    from orgs.services import create_project

    other = create_project(org, "Other", "python")
    foreign = Issue.objects.get(pk=process_event(other, exception_event()).issue_id)
    assert api(member).post(url(foreign, "/comments"), {"text": "x"}, format="json").status_code == 404


# --- bookmarks / subscriptions ----------------------------------------------------------------


def test_bookmark_and_subscribe_single_and_bulk(api, member, admin_user, issue, other_issue, url):
    client = api(member)
    data = client.patch(url(issue), {"isBookmarked": True, "isSubscribed": True}, format="json").json()
    assert data["isBookmarked"] is True and data["isSubscribed"] is True
    # Flags are per user.
    other_view = api(admin_user).get(url(issue)).json()
    assert other_view["isBookmarked"] is False and other_view["isSubscribed"] is False
    client.patch(url(), {"ids": [issue.pk, other_issue.pk], "isBookmarked": True}, format="json")
    assert IssueBookmark.objects.filter(user=member).count() == 2
    client.patch(url(), {"ids": [issue.pk, other_issue.pk], "isBookmarked": False}, format="json")
    assert not IssueBookmark.objects.exists()
    data = client.patch(url(issue), {"isSubscribed": False}, format="json").json()
    assert data["isSubscribed"] is False
    assert IssueSubscription.objects.get(issue=issue, user=member).active is False
    assert client.patch(url(issue), {"isSubscribed": True}, format="json").json()["isSubscribed"] is True


# --- permissions matrix -----------------------------------------------------------------------


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
def test_every_role_can_use_the_workflow(api, role, member, admin_user, owner, issue, other_issue, url):
    user = {"member": member, "admin": admin_user, "owner": owner}[role]
    client = api(user)
    assert client.patch(url(issue), {"assignedTo": user.pk}, format="json").status_code == 200
    assert client.patch(url(issue), {"isBookmarked": True}, format="json").status_code == 200
    assert client.patch(url(issue), {"isSubscribed": True}, format="json").status_code == 200
    assert client.post(url(issue, "/comments"), {"text": "x"}, format="json").status_code == 201
    assert client.get(url(issue, "/activity")).status_code == 200
    assert client.get(url(issue, "/hashes")).status_code == 200
    response = client.post(url(suffix="/merge"), {"ids": [issue.pk, other_issue.pk]}, format="json")
    assert response.status_code == 200
    primary = Issue.objects.get(pk=response.json()["primaryId"])
    hashes = [h["hash"] for h in client.get(url(primary, "/hashes")).json()["results"] if not h["isPrimary"]]
    assert client.post(url(primary, "/unmerge"), {"hashes": hashes}, format="json").status_code == 200


def test_outsiders_and_anonymous(api, outsider, issue, other_issue, url):
    for client, expected in ((api(outsider), 404), (api(), 401)):
        assert client.patch(url(issue), {"isBookmarked": True}, format="json").status_code == expected
        assert client.post(url(issue, "/comments"), {"text": "x"}, format="json").status_code == expected
        assert client.get(url(issue, "/activity")).status_code == expected
        assert client.get(url(issue, "/hashes")).status_code == expected
        assert client.post(url(issue, "/unmerge"), {"hashes": ["a"]}, format="json").status_code == expected
        merge = client.post(url(suffix="/merge"), {"ids": [issue.pk, other_issue.pk]}, format="json")
        assert merge.status_code == expected


# --- mail outbox ------------------------------------------------------------------------------


def test_failed_delivery_is_logged_and_retried_by_worker(
    api, admin_user, member, issue, url, monkeypatch, django_capture_on_commit_callbacks, caplog
):
    calls = []

    def boom(mail):
        calls.append(mail.pk)
        raise OSError("smtp down")

    monkeypatch.setattr(issue_mail, "_send", boom)
    with django_capture_on_commit_callbacks(execute=True):
        response = api(admin_user).patch(url(issue), {"assignedTo": member.pk}, format="json")
    assert response.status_code == 200  # the request never fails because of email
    queued = IssueMail.objects.get()
    assert queued.status == MailStatus.PENDING and queued.attempts == 1 and "smtp down" in queued.last_error
    assert "failed" in caplog.text
    # Fresh mails are left alone by the worker (grace period), then retried until MAX_ATTEMPTS.
    assert issue_mail.send_pending() == 0 and len(calls) == 1
    IssueMail.objects.update(created_at=timezone.now() - timedelta(minutes=5))
    for _ in range(10):
        issue_mail.send_pending()
    queued.refresh_from_db()
    assert queued.status == MailStatus.FAILED and queued.attempts == issue_mail.MAX_ATTEMPTS
    monkeypatch.undo()
    # Old sent / failed mails are cleaned up.
    IssueMail.objects.update(created_at=timezone.now() - timedelta(days=30))
    issue_mail.send_pending()
    assert not IssueMail.objects.exists()


def test_emails_only_go_to_current_members(api, admin_user, member, issue, url, django_capture_on_commit_callbacks):
    IssueSubscription.objects.create(issue=issue, user=member)
    member.is_active = False
    member.save()
    with django_capture_on_commit_callbacks(execute=True):
        api(admin_user).post(url(issue, "/comments"), {"text": "hola"}, format="json")
    assert django_mail.outbox == []


# --- membership removal -----------------------------------------------------------------------


def test_leaving_the_org_clears_workflow_state(api, member, admin_user, org, project, issue, url):
    client = api(member)
    client.patch(url(issue), {"assignedTo": member.pk, "isBookmarked": True}, format="json")
    PinnedSearch.objects.create(user=member, project=project, query="is:unresolved")
    SavedSearch.objects.create(organization=org, owner=member, name="Mía", query="x")
    shared = SavedSearch.objects.create(organization=org, owner=member, name="De todos", visibility="organization")
    Membership.objects.get(organization=org, user=member).delete()
    issue.refresh_from_db()
    assert issue.assigned_to is None
    assert not IssueBookmark.objects.exists() and not IssueSubscription.objects.exists()
    assert not PinnedSearch.objects.exists()
    assert list(SavedSearch.objects.all()) == [shared]
