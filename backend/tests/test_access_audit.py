"""Access feature: audit log entries and the audit-log API."""

from datetime import timedelta

import pytest
from django.utils import timezone

from access import audit
from access.models import AuditLogEntry
from orgs.models import Invitation, Membership, Role, Team

RULE = {
    "name": "Errores en producción",
    "conditions": [{"type": "first_seen"}],
    "filters": [{"type": "environment", "value": "production"}],
    "actions": [{"type": "slack", "url": "https://hooks.example.com/secret"}],
}


def actions(org) -> list[str]:
    return list(AuditLogEntry.objects.filter(organization=org).order_by("id").values_list("action", flat=True))


def last(org) -> AuditLogEntry:
    return AuditLogEntry.objects.filter(organization=org).order_by("-id").first()


def test_member_lifecycle_is_audited(api, org, owner, outsider, make_user):
    client = api(owner)
    base = f"/api/orgs/{org.slug}"
    client.post(f"{base}/invitations", {"email": "new@pattern.pe", "role": "member"}, format="json")
    client.delete(f"{base}/invitations/new@pattern.pe")
    client.post(f"{base}/invitations", {"email": outsider.email, "role": "member"}, format="json")
    client.patch(f"{base}/members/{outsider.pk}", {"role": "admin"}, format="json")
    client.delete(f"{base}/members/{outsider.pk}")
    leaver = make_user("leaver@pattern.pe")
    Membership.objects.create(organization=org, user=leaver, role=Role.MEMBER)
    api(leaver).delete(f"{base}/members/{leaver.pk}")
    client.patch(base, {"name": "Pattern SAC"}, format="json")
    assert actions(org) == [
        "member.invite",
        "invitation.cancel",
        "member.add",
        "member.role",
        "member.remove",
        "member.leave",
        "org.rename",
    ]
    role_change = AuditLogEntry.objects.get(action="member.role")
    assert role_change.actor == owner and role_change.actor_label == owner.email
    assert role_change.target_type == "user" and role_change.target_id == str(outsider.pk)
    assert role_change.target_label == outsider.email and role_change.data == {"from": "member", "to": "admin"}
    assert role_change.ip == "127.0.0.1"
    assert last(org).data == {"from": "Pattern", "to": "Pattern SAC"}


def test_project_key_and_alert_changes_are_audited(api, org, admin_user, pattern_admin):
    client = api(admin_user)
    base = f"/api/orgs/{org.slug}/projects"
    project = client.post(base, {"name": "Web", "platform": "react"}, format="json").json()
    url = f"{base}/{project['slug']}"
    client.patch(url, {"name": "Web App", "platform": "vue", "rateLimitPerMinute": 50}, format="json")
    client.patch(url, {"name": "Web App"}, format="json")  # no change, no entry
    key = client.post(f"{url}/keys", {"label": "CI"}, format="json").json()
    client.patch(f"{url}/keys/{key['id']}", {"active": False}, format="json")
    client.patch(f"{url}/keys/{key['id']}", {"active": True, "label": "CI 2"}, format="json")
    client.delete(f"{url}/keys/{key['id']}")
    rule = client.post(f"{url}/alert-rules", RULE, format="json").json()
    client.patch(f"{url}/alert-rules/{rule['id']}", {"name": "Errores prod"}, format="json")
    client.patch(f"{url}/alert-rules/{rule['id']}", {"name": "Errores prod"}, format="json")  # unchanged
    client.delete(f"{url}/alert-rules/{rule['id']}")
    client.patch(f"{url}/inbound-filters", {"localhost": True}, format="json")
    api(pattern_admin).delete(url)  # deleting a project is reserved to Pattern
    assert actions(org) == [
        "project.create",
        "project.rename",
        "project.platform",
        "project.rate_limit",
        "key.create",
        "key.disable",
        "key.rename",
        "key.enable",
        "key.delete",
        "alert_rule.create",
        "alert_rule.update",
        "alert_rule.delete",
        "inbound_filters.update",
        "project.delete",
    ]
    assert AuditLogEntry.objects.get(action="alert_rule.update").data == {"changed": ["name"]}
    assert AuditLogEntry.objects.get(action="inbound_filters.update").data == {"changed": ["localhost"]}
    assert "hooks.example.com" not in str(list(AuditLogEntry.objects.values_list("data", flat=True)))
    key_entry = AuditLogEntry.objects.get(action="key.create")
    assert key_entry.target_type == "key" and key_entry.target_label == "CI"
    assert key_entry.data["publicKeyPrefix"] == key["publicKey"][:8]
    assert key["publicKey"] not in str(key_entry.data)
    assert AuditLogEntry.objects.get(action="project.rate_limit").data == {"from": None, "to": 50}


def test_team_actions_are_audited(api, org, admin_user, member, project):
    client = api(admin_user)
    base = f"/api/orgs/{org.slug}/teams"
    client.post(base, {"name": "Core"}, format="json")
    client.patch(f"{base}/core", {"name": "Core Team"}, format="json")
    client.post(f"{base}/core/members", {"userId": member.pk}, format="json")
    client.patch(f"{base}/core/members/{member.pk}", {"role": "admin"}, format="json")
    client.post(f"{base}/core/projects", {"project": project.slug}, format="json")
    client.delete(f"{base}/core/projects/{project.slug}")
    client.delete(f"{base}/core/members/{member.pk}")
    client.patch(f"/api/orgs/{org.slug}/security", {"openMembership": False}, format="json")
    client.delete(f"{base}/core")
    assert actions(org) == [
        "team.create",
        "team.rename",
        "team.member_add",
        "team.member_role",
        "team.project_add",
        "team.project_remove",
        "team.member_remove",
        "org.open_membership",
        "team.delete",
    ]
    assert last(org).target_label == "Core Team"


def test_audit_log_api(api, org, owner, admin_user, member):
    for i in range(60):
        audit.log(None, org, "project.create", target=("project", i, f"P{i}"), actor=admin_user)
    audit.log(None, org, "member.add", target=("user", 1, "x@pattern.pe"), actor=owner)
    audit.log(None, org, "team.create", target=("team", 1, "Core"), actor=None)
    url = f"/api/orgs/{org.slug}/audit-log"
    assert api(member).get(url).status_code == 403
    assert api().get(url).status_code == 401

    data = api(admin_user).get(url).json()
    assert data["total"] == 62 and data["pages"] == 2 and data["page"] == 1 and len(data["results"]) == 50
    first = data["results"][0]
    assert first["action"] == "team.create" and first["actor"] is None and first["actionLabel"] == "Equipo creado"
    assert set(first) == {
        "id",
        "action",
        "actionLabel",
        "actor",
        "actorLabel",
        "actorPlatform",
        "targetType",
        "targetId",
        "targetLabel",
        "data",
        "ip",
        "userAgent",
        "createdAt",
    }
    assert {"action": "member.add", "label": "Miembro agregado"} in data["actions"]
    second = data["results"][1]
    assert second["actor"] == {"id": owner.pk, "email": owner.email, "name": "Olga Owner", "picture": None}

    page2 = api(admin_user).get(url, {"page": 2}).json()
    assert len(page2["results"]) == 12
    assert api(admin_user).get(url, {"action": "member.add"}).json()["total"] == 1
    assert api(admin_user).get(url, {"action": "project"}).json()["total"] == 60
    assert api(admin_user).get(url, {"actor": str(owner.pk)}).json()["total"] == 1
    assert api(admin_user).get(url, {"actor": "admin@"}).json()["total"] == 60
    assert api(admin_user).get(url, {"actor": "none"}).json()["total"] == 1
    assert api(admin_user).get(url, {"page": "x"}).status_code == 400


def test_audit_log_is_per_org(api, org, owner, make_user):
    from orgs.models import Organization

    other = Organization.objects.create(name="Other")
    audit.log(None, other, "org.rename", actor=None)
    assert api(owner).get(f"/api/orgs/{org.slug}/audit-log").json()["total"] == 0
    assert api(owner).get(f"/api/orgs/{other.slug}/audit-log").status_code == 404


def test_audit_helper_targets_and_retention(org, owner, settings):
    team = Team.objects.create(organization=org, name="Core")
    entry = audit.log(None, org, "team.create", target=team)
    assert (entry.target_type, entry.target_id, entry.target_label) == ("team", str(team.pk), "Core")
    assert entry.actor is None and entry.ip is None
    invitation = Invitation.objects.create(organization=org, email="i@pattern.pe")
    assert audit.describe(invitation) == ("invitation", str(invitation.pk), "i@pattern.pe")
    old = audit.log(None, org, "org.rename")
    AuditLogEntry.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
    settings.AUDIT_LOG_RETENTION_DAYS = 365
    assert audit.purge_old_entries() == 1
    assert AuditLogEntry.objects.filter(pk=entry.pk).exists()


@pytest.mark.parametrize("header", ["X-Real-IP", "X-Forwarded-For"])
def test_audit_ip_behind_proxy(api, org, owner, settings, header):
    settings.TRUST_PROXY = True
    client = api(owner)
    client.patch(f"/api/orgs/{org.slug}", {"name": "N"}, format="json", headers={header: "203.0.113.9"})
    assert last(org).ip == "203.0.113.9"
