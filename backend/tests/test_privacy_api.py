"""Privacy feature: settings/test/stats API, per-project retention and purge jobs."""

from datetime import timedelta

import pytest
from django.utils import timezone

from access.models import AuditLogEntry
from feedback.models import UserFeedback
from issues.models import Event, Issue
from privacy import jobs
from privacy.models import PrivacySettings, PurgeJob, PurgeStatus, ScrubStat

from .conftest import exception_event


def url(project, suffix=""):
    return f"/api/orgs/{project.organization.slug}/projects/{project.slug}/privacy{suffix}"


# --- settings ---------------------------------------------------------------------------------


def test_defaults_without_a_row(api, member, project):
    response = api(member).get(url(project))
    assert response.status_code == 200
    body = response.json()
    assert body["scrubEmails"] and body["scrubCards"] and body["scrubPhones"] and body["scrubRuc"]
    assert body["scrubDni"] is False
    assert body["scrubIpAddresses"] and body["scrubDenylist"] and body["scrubUserFields"]
    assert "gen_ai.request.messages" in body["denylist"]
    assert body["customRules"] == []
    assert body["retentionDays"] is None
    assert body["effectiveRetentionDays"] == body["maxRetentionDays"] == 30
    assert body["canEdit"] is False
    assert body["updatedAt"] is None
    assert {k["id"] for k in body["dataKinds"]} >= {"issues.events", "feedback.user_feedback"}
    assert not PrivacySettings.objects.exists()


def test_member_cannot_change_settings_and_outsider_gets_404(api, member, outsider, project):
    assert api(member).put(url(project), {"scrubDni": True}, format="json").status_code == 403
    assert api(outsider).get(url(project)).status_code == 404
    assert api().get(url(project)).status_code in (401, 403)


def test_admin_updates_settings_and_it_is_audited(api, admin_user, project):
    # Retention below the default needs a lower minimum, set by Pattern (see test_platform_access.py).
    project.organization.min_retention_days = 1
    project.organization.save(update_fields=["min_retention_days"])
    body = {
        "scrubDni": True,
        "scrubPhones": False,
        "denylist": ["prompt", " Secret_Note ", "PROMPT"],
        "customRules": [{"name": "Pedido", "pattern": r"ORD-\d+", "replacement": "[pedido]", "enabled": True}],
        "retentionDays": 7,
    }
    response = api(admin_user).put(url(project), body, format="json")
    assert response.status_code == 200, response.json()
    data = response.json()
    assert data["scrubDni"] is True and data["scrubPhones"] is False
    assert data["denylist"] == ["prompt", "Secret_Note"]
    assert data["customRules"][0]["name"] == "Pedido" and len(data["customRules"][0]["id"]) == 8
    assert data["retentionDays"] == 7 and data["effectiveRetentionDays"] == 7
    assert data["canEdit"] is True
    entry = AuditLogEntry.objects.get(action="privacy.update")
    assert entry.data["changed"] == ["custom_rules", "denylist", "retention_days", "scrub_dni", "scrub_phones"]
    assert entry.data["retentionDays"] == 7

    # PATCH is partial; unchanged saves are not audited.
    response = api(admin_user).patch(url(project), {"scrubDni": True}, format="json")
    assert response.status_code == 200
    assert response.json()["customRules"][0]["name"] == "Pedido"
    assert AuditLogEntry.objects.filter(action="privacy.update").count() == 1


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"scrubEmails": "yes"}, "verdadero o falso"),
        ({"retentionDays": 31}, "entre 1 y 30"),
        ({"retentionDays": 0}, "entre 1 y 30"),
        ({"customRules": [{"name": "x", "pattern": "(a|aa)+$"}]}, "backtracking"),
        ({"customRules": [{"name": "x", "pattern": "[unclosed"}]}, "inválida"),
        ({"denylist": "prompt"}, "lista"),
    ],
)
def test_settings_validation(api, admin_user, project, body, message):
    response = api(admin_user).put(url(project), body, format="json")
    assert response.status_code == 400
    assert message in response.json()["detail"]


def test_retention_equal_to_global_means_default(api, admin_user, project):
    response = api(admin_user).put(url(project), {"retentionDays": 30}, format="json")
    assert response.json()["retentionDays"] is None


# --- test box ---------------------------------------------------------------------------------


def test_probar_uses_saved_rules_for_members(api, member, project):
    response = api(member).post(url(project, "/test"), {"text": "ana@pattern.pe y 987654321"}, format="json")
    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "[email] y [telefono]"
    assert body["total"] == 2
    assert {m["rule"] for m in body["matches"]} == {"email", "phone"}


def test_probar_with_unsaved_rules_requires_admin(api, member, admin_user, project):
    overrides = {
        "customRules": [{"id": "abcdef01", "name": "Pedido", "pattern": r"ORD-\d+", "replacement": "[pedido]"}]
    }
    payload = {"text": "pedido ORD-12 de ana@pattern.pe", "settings": overrides}
    assert api(member).post(url(project, "/test"), payload, format="json").status_code == 403
    response = api(admin_user).post(url(project, "/test"), payload, format="json")
    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "pedido [pedido] de [email]"
    assert {"rule": "custom:abcdef01", "label": "Pedido", "count": 1} in body["matches"]
    assert not PrivacySettings.objects.exists()  # never saved


def test_probar_and_stats_tolerate_a_stored_rule_without_id(api, member, project):
    # Rows written outside the API (older data, scripts) may lack the id the validator assigns.
    rule = {"name": "Pedido", "pattern": r"ORD-\d+", "replacement": "[pedido]", "enabled": True}
    PrivacySettings.objects.create(project=project, custom_rules=[rule])
    response = api(member).post(url(project, "/test"), {"text": "pedido ORD-12"}, format="json")
    assert response.status_code == 200
    assert response.json()["result"] == "pedido [pedido]"
    assert api(member).get(url(project, "/stats")).status_code == 200


def test_probar_validation(api, admin_user, project):
    assert api(admin_user).post(url(project, "/test"), {}, format="json").status_code == 400
    assert api(admin_user).post(url(project, "/test"), {"text": "x" * 10_001}, format="json").status_code == 400
    bad = {"text": "x", "settings": {"customRules": [{"name": "m", "pattern": "(a|aa)+$"}]}}
    assert "backtracking" in api(admin_user).post(url(project, "/test"), bad, format="json").json()["detail"]
    assert not ScrubStat.objects.exists()


# --- stats ------------------------------------------------------------------------------------


def test_stats(api, member, project):
    today = timezone.now().date()
    ScrubStat.objects.create(project=project, date=today, rule="email", count=5)
    ScrubStat.objects.create(project=project, date=today - timedelta(days=2), rule="email", count=2)
    ScrubStat.objects.create(project=project, date=today, rule="custom:deadbeef", count=1)
    ScrubStat.objects.create(project=project, date=today - timedelta(days=40), rule="ip", count=9)
    body = api(member).get(url(project, "/stats")).json()
    assert body["days"] == 30
    assert body["total"] == 8
    assert body["byRule"] == {"email": 7, "custom:deadbeef": 1}
    assert len(body["series"]) == 30 and body["series"][-1] == {"date": today.isoformat(), "count": 6}
    assert {"id": "custom:deadbeef", "label": "Regla eliminada"} in body["rules"]
    assert {"id": "email", "label": "Correos electrónicos"} in body["rules"]


# --- retention --------------------------------------------------------------------------------


def _event(send_event, project, days_ago, **extra):
    event_id = send_event(exception_event(**extra))
    Event.objects.filter(project=project, event_id=event_id).update(timestamp=timezone.now() - timedelta(days=days_ago))
    return event_id


def test_per_project_retention_deletes_old_rows_and_orphan_issues(send_event, project, org):
    from orgs.services import create_project

    old = _event(send_event, project, 10, exc_type="OldError")
    recent = _event(send_event, project, 1, exc_type="NewError")
    UserFeedback.objects.create(
        project=project, feedback_id="a" * 32, source="api", message="m", created_at=timezone.now() - timedelta(days=9)
    )
    UserFeedback.objects.create(project=project, feedback_id="b" * 32, source="api", message="m")
    other = create_project(org, "Otro", "python")
    PrivacySettings.objects.create(project=project, retention_days=7)
    PrivacySettings.objects.create(project=other, retention_days=None)

    report = jobs.apply_retention()
    assert report == {project.pk: {"issues.events": 1, "feedback.user_feedback": 1, "issues": 1}}
    assert list(Event.objects.filter(project=project).values_list("event_id", flat=True)) == [recent]
    assert not Event.objects.filter(event_id=old).exists()
    assert list(Issue.objects.filter(project=project).values_list("title", flat=True)) == ["NewError: boom"]
    assert UserFeedback.objects.filter(project=project).count() == 1


def test_retention_never_exceeds_global(project, settings):
    config = PrivacySettings(project=project, retention_days=20)
    settings.EVENT_RETENTION_DAYS = 10
    from privacy.services import effective_retention_days

    assert effective_retention_days(config) == 10


# --- purges -----------------------------------------------------------------------------------


def _purge_body(project, **extra):
    now = timezone.now()
    body = {
        "from": (now - timedelta(days=5)).isoformat(),
        "to": (now - timedelta(days=2)).isoformat(),
        "confirm": project.slug,
    }
    body.update(extra)
    return body


def test_purge_is_queued_audited_and_processed_by_the_worker(api, admin_user, send_event, project, pattern_admin):
    inside = _event(send_event, project, 3, exc_type="Inside")
    shared_old = _event(send_event, project, 4, exc_type="Shared")
    shared_new = _event(send_event, project, 0, exc_type="Shared")
    outside = _event(send_event, project, 8, exc_type="Outside")

    response = api(pattern_admin).post(url(project, "/purges"), _purge_body(project), format="json")
    assert response.status_code == 201, response.json()
    job = response.json()
    assert job["status"] == "pending" and job["kinds"] == [] and job["requestedBy"]["email"] == pattern_admin.email
    # Nothing is deleted in the request.
    assert Event.objects.filter(project=project).count() == 4
    entry = AuditLogEntry.objects.get(action="privacy.purge")
    assert entry.data["job"] == job["id"] and entry.data["kinds"] == "all"

    processed = jobs.process_purges()
    assert processed.status == PurgeStatus.DONE
    assert processed.counts == {"issues.events": 2, "issues": 1}
    remaining = set(Event.objects.filter(project=project).values_list("event_id", flat=True))
    assert remaining == {shared_new, outside}
    assert inside not in remaining and shared_old not in remaining
    shared = Issue.objects.get(project=project, title="Shared: boom")
    assert shared.times_seen == 1
    assert not Issue.objects.filter(project=project, title="Inside: boom").exists()
    assert AuditLogEntry.objects.filter(action="privacy.purge_done").exists()

    listed = api(admin_user).get(url(project, "/purges")).json()["results"]
    assert listed[0]["status"] == "done" and listed[0]["total"] == 2 and listed[0]["finishedAt"]
    detail = api(admin_user).get(url(project, f"/purges/{job['id']}"))
    assert detail.status_code == 200 and detail.json()["counts"]["issues.events"] == 2
    assert jobs.process_purges() is None


def test_purge_runs_in_batches_across_worker_ticks(admin_user, send_event, project, monkeypatch):
    monkeypatch.setattr(jobs, "DELETE_BATCH", 2)
    for _ in range(5):
        _event(send_event, project, 3)
    job = PurgeJob.objects.create(
        project=project, date_from=timezone.now() - timedelta(days=5), date_to=timezone.now() - timedelta(days=2)
    )
    first = jobs.process_purges(max_batches=2)
    assert first.status == PurgeStatus.RUNNING and first.counts == {"issues.events": 4}
    final = jobs.process_purges(max_batches=2)
    assert final.pk == job.pk and final.status == PurgeStatus.DONE
    assert final.counts["issues.events"] == 5
    assert not Event.objects.filter(project=project).exists()


def test_purge_filters_by_environment_and_kind(api, admin_user, send_event, project, pattern_admin):
    prod = _event(send_event, project, 3, environment="production")
    staging = _event(send_event, project, 3, environment="staging")
    UserFeedback.objects.create(
        project=project,
        feedback_id="c" * 32,
        source="api",
        message="m",
        environment="staging",
        created_at=timezone.now() - timedelta(days=3),
    )
    body = _purge_body(project, environment="staging", kinds=["issues.events"])
    assert api(pattern_admin).post(url(project, "/purges"), body, format="json").status_code == 201
    job = jobs.process_purges()
    assert job.counts == {"issues.events": 1}
    assert set(Event.objects.values_list("event_id", flat=True)) == {prod}
    assert not Event.objects.filter(event_id=staging).exists()
    assert UserFeedback.objects.count() == 1


def test_erase_a_user(api, admin_user, send_event, project, pattern_admin):
    keep = _event(send_event, project, 3, user={"id": "store-1"})
    gone = _event(send_event, project, 3, user={"id": "store-2"})
    body = _purge_body(project, userId="store-2")
    response = api(pattern_admin).post(url(project, "/purges"), body, format="json")
    assert response.status_code == 201
    assert response.json()["eraseUser"] is True
    job = jobs.process_purges()
    assert job.counts == {"issues.events": 1}
    assert job.user_id == "st…"  # not kept once done
    assert set(Event.objects.values_list("event_id", flat=True)) == {keep}
    assert gone not in set(Event.objects.values_list("event_id", flat=True))
    audit = AuditLogEntry.objects.get(action="privacy.purge")
    assert "store-2" not in str(audit.data)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"confirm": "otro"}, "slug"),
        ({"kinds": ["nope"]}, "desconocido"),
        ({"userId": "x", "kinds": ["feedback.user_feedback"]}, "eventos"),
    ],
)
def test_purge_validation(api, admin_user, project, extra, message, pattern_admin):
    response = api(pattern_admin).post(url(project, "/purges"), _purge_body(project, **extra), format="json")
    assert response.status_code == 400
    assert message in response.json()["detail"]
    assert not PurgeJob.objects.exists()


def test_purge_dates_must_be_ordered(api, admin_user, project, pattern_admin):
    now = timezone.now()
    body = {"from": now.isoformat(), "to": (now - timedelta(days=1)).isoformat(), "confirm": project.slug}
    response = api(pattern_admin).post(url(project, "/purges"), body, format="json")
    assert response.status_code == 400


def test_members_can_list_but_not_create_purges(api, member, project):
    assert api(member).get(url(project, "/purges")).status_code == 200
    assert api(member).post(url(project, "/purges"), _purge_body(project), format="json").status_code == 403
    assert api(member).get(url(project, "/purges/999")).status_code == 404


def test_periodic_jobs_are_registered():
    from warden.periodic import jobs as periodic_jobs

    names = {job.name for job in periodic_jobs()}
    assert {"privacy.retention", "privacy.purges"} <= names
