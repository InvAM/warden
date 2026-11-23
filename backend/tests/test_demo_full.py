"""The dev-only demo seeds (`warden_demo_full` and the `warden_demo_more` it calls)."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from alerts.models import AlertRule, MetricAlert
from feedback.models import UserFeedback
from issues.models import Issue, IssueStatus
from logs.models import LogEntry
from monitors.models import Monitor, UptimeMonitor
from orgs.models import Invitation, Membership, Organization, Team
from replays.models import Replay
from servers.models import Host
from tests.profiling_support import profile_storage  # noqa: F401  (fixture)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("profile_storage")]


@pytest.mark.parametrize("command", ["warden_demo_full", "warden_demo_more"])
def test_demo_seeds_refuse_to_run_without_debug(settings, command):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command(command, stdout=StringIO())


def test_demo_full_quick_run_fills_every_area(settings, django_capture_on_commit_callbacks):
    settings.DEBUG = True
    with django_capture_on_commit_callbacks(execute=True):
        call_command("warden_demo_full", "--quick", stdout=StringIO())

    org = Organization.objects.get(slug="pattern")
    assert set(org.projects.values_list("slug", flat=True)) >= {"tienda", "web", "blog"}
    issues = Issue.objects.filter(project__organization=org)
    assert issues.count() >= 30
    assert {IssueStatus.RESOLVED, IssueStatus.IGNORED, IssueStatus.UNRESOLVED} <= set(
        issues.values_list("status", flat=True)
    )
    assert issues.exclude(assigned_to=None).exists()
    assert set(issues.values_list("level", flat=True)) >= {"error", "warning", "info"}
    assert LogEntry.objects.filter(project__organization=org).count() >= 300
    assert Host.objects.filter(organization=org).count() == 3
    assert AlertRule.objects.filter(project__slug="tienda").count() >= 3
    assert MetricAlert.objects.filter(project__slug="tienda").exists()
    assert Monitor.objects.exists() and UptimeMonitor.objects.exists()
    assert Replay.objects.exists() and UserFeedback.objects.exists()
    assert Team.objects.filter(organization=org).count() == 2
    assert Membership.objects.filter(organization=org).count() == 6
    assert Invitation.objects.filter(organization=org).count() == 2
    # Only synthetic people: every demo member besides the dev login uses example.com.
    emails = set(Membership.objects.filter(organization=org).values_list("user__email", flat=True))
    assert all(e.endswith("@example.com") for e in emails - {"dev@pattern.pe"})

    # --reset rebuilds instead of piling up duplicates.
    with django_capture_on_commit_callbacks(execute=True):
        call_command("warden_demo_full", "--quick", "--reset", stdout=StringIO())
    assert Membership.objects.filter(organization=org).count() == 6
    assert AlertRule.objects.filter(project__slug="tienda").count() == 3


def test_demo_procesos_adds_linked_processes_and_recorded_sessions(settings, django_capture_on_commit_callbacks):
    from performance.models import AgentRun, ErrorTraceLink, Transaction
    from replays.models import ReplayInteraction

    settings.DEBUG = True
    with pytest.raises(CommandError, match="warden_demo_full"):
        call_command("warden_demo_procesos", "--quick", stdout=StringIO())
    with django_capture_on_commit_callbacks(execute=True):
        call_command("warden_demo_full", "--quick", stdout=StringIO())
        before = Replay.objects.count()
        call_command("warden_demo_procesos", "--quick", stdout=StringIO())

    names = set(Transaction.objects.filter(project__slug="tienda").values_list("name", flat=True))
    assert {"consultar_stock", "POST /api/checkout", "generar_factura", "sincronizar_inventario"} <= names
    # Every failed run has its error tied to the step that broke, and its logs carry the step too.
    broken = Transaction.objects.filter(name="consultar_stock", is_failure=True).first()
    link = ErrorTraceLink.objects.get(trace_id=broken.trace_id)
    assert link.span_id and LogEntry.objects.filter(trace_id=broken.trace_id).exclude(span_id="").exists()
    # A normal request with an agent inside, and a trace that crosses two projects.
    assert AgentRun.objects.filter(transaction_name="POST /api/asistente/mensaje", name="asistente-ventas").exists()
    page = Transaction.objects.filter(project__slug="web", name="/pedidos/:id").first()
    assert Transaction.objects.filter(project__slug="tienda", trace_id=page.trace_id).exists()
    # Recorded sessions: tied to their checkout, with the points of the heatmaps.
    assert Replay.objects.count() > before
    checkout = Transaction.objects.filter(name="POST /api/checkout").values_list("trace_id", flat=True)
    assert any(set(r.trace_ids) & set(checkout) for r in Replay.objects.all())
    kinds = set(ReplayInteraction.objects.values_list("kind", flat=True))
    assert {"click", "scroll"} <= kinds
    assert ReplayInteraction.objects.filter(path="/checkout", target="button#pagar").exists()


def test_demo_procesos_refuses_to_run_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("warden_demo_procesos", stdout=StringIO())
