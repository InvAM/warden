from datetime import timedelta

import pytest
from django.utils import timezone

from alerts.worker import cleanup
from issues.models import Event
from orgs.models import RateLimitWindow

from .conftest import exception_event, make_envelope


def test_events_over_the_project_limit_get_429_with_sentry_headers(project, ingest, settings):
    project.rate_limit_per_minute = 2
    project.save()
    for _ in range(2):
        assert ingest(make_envelope([exception_event()])).status_code == 200
    response = ingest(make_envelope([exception_event()]))
    assert response.status_code == 429
    retry = int(response["Retry-After"])
    assert 1 <= retry <= 60
    assert response["X-Sentry-Rate-Limits"] == f"{retry}:error;default;security:project:rate_limited"
    assert response["Access-Control-Allow-Origin"] == "*"
    assert "límite" in response.json()["detail"]
    assert Event.objects.filter(project=project).count() == 2


def test_store_endpoint_is_limited_too(project, project_key, client):
    project.rate_limit_per_minute = 1
    project.save()
    auth = {"HTTP_X_SENTRY_AUTH": f"Sentry sentry_key={project_key.public_key}, sentry_version=7"}
    url = f"/api/{project.pk}/store/"
    assert client.post(url, data=exception_event(), content_type="application/json", **auth).status_code == 200
    assert client.post(url, data=exception_event(), content_type="application/json", **auth).status_code == 429


def test_batch_that_does_not_fit_is_rejected_whole(project, ingest):
    project.rate_limit_per_minute = 3
    project.save()
    assert ingest(make_envelope([exception_event(), exception_event()])).status_code == 200
    assert ingest(make_envelope([exception_event(), exception_event()])).status_code == 429
    assert Event.objects.filter(project=project).count() == 2


def test_envelopes_without_events_are_not_counted(project, ingest):
    project.rate_limit_per_minute = 1
    project.save()
    session = ({"type": "session"}, b'{"sid": "abc"}')
    for _ in range(5):
        assert ingest(make_envelope(extra_items=[session])).status_code == 200
    assert ingest(make_envelope([exception_event()])).status_code == 200


def test_default_limit_from_settings_and_zero_means_unlimited(project, ingest, settings):
    settings.WARDEN_DEFAULT_RATE_LIMIT = 1
    assert ingest(make_envelope([exception_event()])).status_code == 200
    assert ingest(make_envelope([exception_event()])).status_code == 429

    project.rate_limit_per_minute = 0
    project.save()
    for _ in range(5):
        assert ingest(make_envelope([exception_event()])).status_code == 200


def test_new_minute_starts_a_new_window(project, ingest):
    project.rate_limit_per_minute = 1
    project.save()
    assert ingest(make_envelope([exception_event()])).status_code == 200
    # Pretend the previous request happened a minute ago.
    RateLimitWindow.objects.update(window_start=timezone.now().replace(second=0, microsecond=0) - timedelta(minutes=1))
    assert ingest(make_envelope([exception_event()])).status_code == 200


@pytest.mark.django_db
def test_cleanup_drops_old_windows(project):
    now = timezone.now().replace(second=0, microsecond=0)
    RateLimitWindow.objects.create(project=project, window_start=now - timedelta(hours=2), count=5)
    RateLimitWindow.objects.create(project=project, window_start=now, count=5)
    cleanup()
    assert list(RateLimitWindow.objects.values_list("window_start", flat=True)) == [now]


def test_admin_sets_rate_limit_and_member_cannot(project, org, admin_user, member, api):
    url = f"/api/orgs/{org.slug}/projects/{project.slug}"
    detail = api(admin_user).get(url).json()
    assert detail["rateLimitPerMinute"] is None
    assert detail["defaultRateLimitPerMinute"] == 600

    response = api(admin_user).patch(url, {"rateLimitPerMinute": 120}, format="json")
    assert response.status_code == 200
    assert response.json()["rateLimitPerMinute"] == 120
    assert api(admin_user).patch(url, {"rateLimitPerMinute": None}, format="json").json()["rateLimitPerMinute"] is None
    assert api(admin_user).patch(url, {"rateLimitPerMinute": -1}, format="json").status_code == 400
    assert api(member).patch(url, {"rateLimitPerMinute": 5}, format="json").status_code == 403
