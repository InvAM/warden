"""Logs feature: search / histogram / labels / context / tail / settings / usage, permissions, retention and purges."""

from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from ingest.hooks import IngestContext
from logs import jobs
from logs.ingestion import store
from logs.models import LogDailyStat, LogEntry, LogSettings, LogStream
from logs.normalize import LogRecord, finalize
from orgs.services import create_project
from privacy import jobs as privacy_jobs
from privacy.models import PrivacySettings, PurgeJob, PurgeStatus
from warden.retention import project_data

# --- helpers (logs feature) -------------------------------------------------------------------------------


def add(project, body, *, labels=None, ago=0, attributes=None, trace_id="", severity=""):
    record = finalize(
        LogRecord(
            labels=labels or {"app": "api", "env": "qa"},
            timestamp=timezone.now() - timedelta(seconds=ago),
            body=body,
            attributes=attributes or {},
            trace_id=trace_id,
            severity=severity,
        )
    )
    result = store(IngestContext(project=project), [record], "loki")
    assert result.accepted == 1, result
    return LogEntry.objects.filter(project=project).order_by("-id").first()


def url(project, suffix=""):
    return f"/api/orgs/{project.organization.slug}/projects/{project.slug}/logs{suffix}"


@pytest.fixture
def seeded(project):
    add(project, "GET /health 200 level=info", ago=50)
    add(project, 'level=error msg="Timeout al llamar a pagos"', ago=40, trace_id="a" * 32)
    add(project, 'level=warn msg="reintento" user=ana', ago=30, labels={"app": "worker", "env": "qa"})
    add(project, '{"level":"error","status":503,"path":"/pay"}', ago=20, labels={"app": "api", "env": "prod"})
    add(project, '{"level":"info","status":200,"path":"/home"}', ago=10, labels={"app": "api", "env": "prod"})
    return project


def bodies(response):
    assert response.status_code == 200, response.content
    return [r["body"] for r in response.json()["results"]]


# --- search -----------------------------------------------------------------------------------------------


def test_search_newest_first_with_cursor(api, member, seeded):
    client = api(member)
    first = client.get(url(seeded), {"limit": 2})
    data = first.json()
    assert len(data["results"]) == 2
    assert data["results"][0]["body"].startswith('{"level":"info"')
    assert data["nextCursor"]
    row = data["results"][0]
    assert set(row) >= {"id", "timestamp", "severity", "body", "labels", "attributes", "traceId", "cursor"}
    assert row["labels"] == {"app": "api", "env": "prod"}
    rest = client.get(url(seeded), {"limit": 10, "cursor": data["nextCursor"]})
    assert len(rest.json()["results"]) == 3
    assert rest.json()["nextCursor"] is None


def test_logql_selector_and_line_filters(api, member, seeded):
    client = api(member)
    assert len(bodies(client.get(url(seeded), {"query": '{app="api"}'}))) == 4
    assert bodies(client.get(url(seeded), {"query": '{app=~"work.*"}'})) == ['level=warn msg="reintento" user=ana']
    assert len(bodies(client.get(url(seeded), {"query": '{env!="prod"}'}))) == 3
    assert bodies(client.get(url(seeded), {"query": '{app="api"} |= "Timeout"'})) == [
        'level=error msg="Timeout al llamar a pagos"'
    ]
    assert bodies(client.get(url(seeded), {"query": '{app="api"} |= "timeout"'})) == []  # case-sensitive
    assert len(bodies(client.get(url(seeded), {"query": '{} != "status"'}))) == 3
    assert len(bodies(client.get(url(seeded), {"query": '{} |~ "status\\":5[0-9]{2}"'}))) == 1
    assert len(bodies(client.get(url(seeded), {"query": '{} |~ "(?i)TIMEOUT|reintento"'}))) == 2
    assert len(bodies(client.get(url(seeded), {"query": '{} !~ "level=(error|warn)"'}))) == 3


def test_level_matcher_maps_to_severity(api, member, seeded):
    client = api(member)
    results = client.get(url(seeded), {"query": '{level="error"}'}).json()["results"]
    assert {r["severity"] for r in results} == {"error"}
    assert len(results) == 2
    assert len(bodies(client.get(url(seeded), {"query": '{level=~"warn|error"}'}))) == 3


def test_plain_filters(api, member, seeded):
    client = api(member)
    assert len(bodies(client.get(url(seeded), {"search": "TIMEOUT"}))) == 1  # case-insensitive
    assert len(bodies(client.get(url(seeded), {"severity": "error,warn"}))) == 3
    assert len(bodies(client.get(url(seeded), {"traceId": "a" * 32}))) == 1
    assert len(bodies(client.get(url(seeded), {"environment": "prod"}))) == 2
    assert len(bodies(client.get(url(seeded), {"regex": "status.:2"}))) == 1


def test_json_stage_and_label_filters(api, member, seeded):
    client = api(member)
    response = client.get(url(seeded), {"query": '{app="api"} | json | status >= 500'})
    data = response.json()
    assert bodies(response) == ['{"level":"error","status":503,"path":"/pay"}']
    assert data["results"][0]["extracted"] == {"status": 503, "path": "/pay"}
    assert data["partial"] is False
    assert len(bodies(client.get(url(seeded), {"query": '{} | logfmt | user="ana"'}))) == 1
    assert len(bodies(client.get(url(seeded), {"query": '{} | json | __error__=""'}))) == 2
    assert len(bodies(client.get(url(seeded), {"query": '{} | level="error"'}))) == 2


def test_json_filter_pagination(api, member, project):
    for i in range(7):
        add(project, f'{{"n":{i}}}', ago=60 - i)
    client = api(member)
    first = client.get(url(project), {"query": "{} | json | n >= 2", "limit": 3}).json()
    assert [r["body"] for r in first["results"]] == ['{"n":6}', '{"n":5}', '{"n":4}']
    second = client.get(url(project), {"query": "{} | json | n >= 2", "limit": 3, "cursor": first["nextCursor"]})
    assert bodies(second) == ['{"n":3}', '{"n":2}']
    assert second.json()["nextCursor"] is None


def test_time_range(api, member, project):
    add(project, "viejo", ago=3 * 3600)
    add(project, "nuevo", ago=60)
    client = api(member)
    assert bodies(client.get(url(project))) == ["nuevo"]
    assert bodies(client.get(url(project), {"period": "6h"})) == ["nuevo", "viejo"]
    start = (timezone.now() - timedelta(hours=4)).isoformat()
    end = (timezone.now() - timedelta(hours=2)).isoformat()
    assert bodies(client.get(url(project), {"start": start, "end": end})) == ["viejo"]


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({"query": 'rate({app="x"}[5m])'}, "métricas"),
        ({"query": "{app=}"}, "comillas"),
        ({"period": "3y"}, "Periodo inválido"),
        ({"start": "ayer"}, "Fecha inválida"),
        ({"severity": "loud"}, "Severidad"),
        ({"traceId": "xyz"}, "traceId"),
        ({"regex": "(("}, "regular"),
        ({"cursor": "nope"}, "Cursor"),
    ],
)
def test_bad_requests_have_spanish_detail(api, member, seeded, params, fragment):
    response = api(member).get(url(seeded), params)
    assert response.status_code == 400
    assert fragment in response.json()["detail"]


def test_sqlite_regex_timeout_is_400(api, member, project):
    if connection.vendor != "sqlite":
        pytest.skip("PostgreSQL's regex engine does not backtrack; it is bounded by statement_timeout instead")
    add(project, "a" * 32 + "!")
    response = api(member).get(url(project), {"regex": "(a|aa)+$"})
    assert response.status_code == 400
    assert "tardó demasiado" in response.json()["detail"]


@pytest.mark.postgres
def test_postgres_trigram_index_and_statement_timeout(api, member, project, settings):
    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL (set DATABASE_URL)")
    with connection.cursor() as cursor:
        cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'logs_entry_body_trgm'")
        assert "gin_trgm_ops" in cursor.fetchone()[0]
    add(project, "Pedido 55 con TIMEOUT de pagos")
    add(project, "otra cosa")
    qs = LogEntry.objects.filter(body__icontains="timeout")  # tiny table: no project filter, or that index wins
    with connection.cursor() as cursor:
        cursor.execute("SET enable_seqscan = off")
        try:
            assert "logs_entry_body_trgm" in qs.explain()
            assert "logs_entry_body_trgm" in LogEntry.objects.filter(body__logs_contains="TIMEOUT").explain()
        finally:
            cursor.execute("SET enable_seqscan = on")
    assert bodies(api(member).get(url(project), {"query": '{} |= "TIMEOUT"'})) == ["Pedido 55 con TIMEOUT de pagos"]
    assert bodies(api(member).get(url(project), {"query": '{} |= "timeout"'})) == []
    settings.WARDEN_LOG_QUERY_TIMEOUT_MS = 1000
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(0)")  # connection is fine before the guarded query
    from logs.query import SearchError, guarded

    with pytest.raises(SearchError):
        with guarded(), connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")


# --- histogram, labels, context, tail ---------------------------------------------------------------------


def test_histogram_by_severity(api, member, seeded):
    data = api(member).get(url(seeded, "/histogram"), {"period": "1h"}).json()
    assert data["total"] == 5
    assert data["bucketSeconds"] == 60
    totals = {}
    for bucket in data["buckets"]:
        for severity, count in bucket["counts"].items():
            totals[severity] = totals.get(severity, 0) + count
        assert bucket["total"] == sum(bucket["counts"].values())
    assert totals == {"error": 2, "info": 2, "warn": 1}
    filtered = api(member).get(url(seeded, "/histogram"), {"query": "{} | json | status >= 500"}).json()
    assert filtered["total"] == 1


def test_labels_browser(api, member, seeded):
    data = api(member).get(url(seeded, "/labels")).json()
    names = {label["name"]: label for label in data["labels"]}
    assert set(names) == {"app", "env"}
    assert names["app"]["values"] == [{"value": "api", "count": 4}, {"value": "worker", "count": 1}]
    assert names["env"]["valueCount"] == 2
    assert {s["severity"]: s["count"] for s in data["severities"]} == {"info": 2, "warn": 1, "error": 2}
    values = api(member).get(url(seeded, "/labels/app/values")).json()["values"]
    assert values == ["api", "worker"]


def test_context(api, member, project):
    entries = [add(project, f"linea {i}", ago=100 - i) for i in range(10)]
    add(project, "otro stream", ago=95, labels={"app": "other"})
    target = entries[5]
    data = api(member).get(url(project, f"/{target.pk}/context"), {"before": 2, "after": 3}).json()
    assert data["entry"]["body"] == "linea 5"
    assert [r["body"] for r in data["before"]] == ["linea 3", "linea 4"]
    assert [r["body"] for r in data["after"]] == ["linea 6", "linea 7", "linea 8"]
    single = api(member).get(url(project, f"/{target.pk}")).json()
    assert single["body"] == "linea 5"
    assert api(member).get(url(project, "/999999/context")).status_code == 404


def test_tail_polls_after_id(api, member, project):
    client = api(member)
    add(project, "antes")
    start = client.get(url(project, "/tail")).json()
    assert start["results"] == []
    add(project, "nueva 1")
    add(project, "ignorada", labels={"app": "other"})
    add(project, "nueva 2")
    data = client.get(url(project, "/tail"), {"afterId": start["lastId"], "query": '{app="api"}'}).json()
    assert [r["body"] for r in data["results"]] == ["nueva 1", "nueva 2"]
    again = client.get(url(project, "/tail"), {"afterId": data["lastId"]}).json()
    assert again["results"] == []


# --- settings and usage -----------------------------------------------------------------------------------


def test_settings_and_usage(api, member, admin_user, project, settings):
    settings.WARDEN_LOG_RETENTION_DAYS = 14
    data = api(member).get(url(project, "/settings")).json()
    assert data["lokiPushUrl"] == "https://warden.example.com/loki/api/v1/push"
    assert data["projectId"] == project.pk
    assert data["publicKey"] == project.keys.first().public_key
    assert data["effective"]["retentionDays"] == 14
    assert api(member).put(url(project, "/settings"), {"retentionDays": 3}, format="json").status_code == 403
    # Below the default (14 days) only with a lower minimum, set by Pattern.
    assert api(admin_user).put(url(project, "/settings"), {"retentionDays": 3}, format="json").status_code == 400
    project.organization.min_retention_days = 1
    project.organization.save(update_fields=["min_retention_days"])
    response = api(admin_user).put(
        url(project, "/settings"), {"retentionDays": 3, "dailyQuotaMb": 50, "maxStreams": 10}, format="json"
    )
    assert response.status_code == 200, response.content
    assert response.json()["effective"] == {
        "retentionDays": 3,
        "dailyQuotaMb": 50,
        "rateLimitPerMinute": response.json()["defaults"]["rateLimitPerMinute"],
        "maxStreams": 10,
    }
    bad = api(admin_user).put(url(project, "/settings"), {"retentionDays": 9999}, format="json")
    assert bad.status_code == 400 and "retención" in bad.json()["detail"]

    add(project, "uno")
    usage = api(member).get(url(project, "/usage"), {"days": 7}).json()
    assert len(usage["days"]) == 7
    assert usage["today"]["acceptedLines"] == 1
    assert usage["quotaBytes"] == 50 * 1024 * 1024
    assert usage["streamCount"] == 1


# --- permissions ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "suffix", ["", "/histogram", "/labels", "/labels/app/values", "/tail", "/settings", "/usage", "/1/context"]
)
def test_non_members_get_404(api, outsider, member, project, suffix):
    response = api(outsider).get(url(project, suffix))
    assert response.status_code == 404
    assert api().get(url(project, suffix)).status_code in (401, 403)


def test_other_project_entries_are_not_visible(api, member, org, project):
    other = create_project(org, "Otro", "python")
    entry = add(other, "secreto")
    assert api(member).get(url(project, f"/{entry.pk}/context")).status_code == 404
    assert bodies(api(member).get(url(project))) == []


# --- retention and purges ---------------------------------------------------------------------------------


def test_retention_job(project, org, settings):
    settings.WARDEN_LOG_RETENTION_DAYS = 14
    other = create_project(org, "Otro", "python")
    LogSettings.objects.create(project=other, retention_days=2)
    keep = add(project, "reciente", ago=86400)
    old = add(project, "viejo")
    LogEntry.objects.filter(pk=old.pk).update(timestamp=timezone.now() - timedelta(days=20))
    other_old = add(other, "viejo otro")
    other_keep = add(other, "reciente otro")
    LogEntry.objects.filter(pk=other_old.pk).update(timestamp=timezone.now() - timedelta(days=3))
    empty = LogStream.objects.create(
        project=project,
        labels={"app": "muerto"},
        labels_hash="f" * 40,
        first_seen=timezone.now() - timedelta(days=30),
        last_seen=timezone.now() - timedelta(days=30),
    )
    LogDailyStat.objects.create(project=project, date=(timezone.now() - timedelta(days=500)).date())

    result = jobs.retention()
    assert result == {"entries": 2, "streams": 1}
    assert set(LogEntry.objects.values_list("pk", flat=True)) == {keep.pk, other_keep.pk}
    assert not LogStream.objects.filter(pk=empty.pk).exists()
    assert LogDailyStat.objects.filter(date__lt=timezone.now().date() - timedelta(days=400)).count() == 0


def test_registered_for_privacy_retention_and_purges(project):
    kinds = {kind.name: kind for kind in project_data()}
    assert kinds["logs.entries"].model is LogEntry
    assert kinds["logs.entries"].time_field == "timestamp"
    old = add(project, "hace 10 días")
    LogEntry.objects.filter(pk=old.pk).update(timestamp=timezone.now() - timedelta(days=10))
    recent = add(project, "hoy")

    PrivacySettings.objects.create(project=project, retention_days=7)
    report = privacy_jobs.apply_retention()
    assert report[project.pk]["logs.entries"] == 1
    assert list(LogEntry.objects.values_list("pk", flat=True)) == [recent.pk]

    job = PurgeJob.objects.create(
        project=project,
        date_from=timezone.now() - timedelta(hours=1),
        date_to=timezone.now() + timedelta(hours=1),
        kinds=["logs.entries"],
    )
    done = privacy_jobs.process_purges()
    assert done.pk == job.pk and done.status == PurgeStatus.DONE
    assert done.counts == {"logs.entries": 1}
    assert not LogEntry.objects.exists()


def test_privacy_kind_label():
    assert privacy_jobs.KIND_LABELS["logs.entries"] == "Logs"
