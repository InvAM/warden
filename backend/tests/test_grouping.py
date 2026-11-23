import pytest

from alerts.models import Notification
from ingest.grouping import compute_grouping, normalize_filename
from ingest.normalize import normalize_event
from issues.models import Event, Issue, IssueStatus

from .conftest import exception_event


def frames(lines, filename="app/views.py"):
    return [
        {
            "filename": "django/core/handlers/base.py",
            "module": "django.core.handlers.base",
            "function": "_get_response",
            "lineno": lines[0],
            "in_app": False,
        },
        {"filename": filename, "module": None, "function": "index", "lineno": lines[1], "in_app": True},
    ]


def group(raw):
    from django.utils import timezone

    return compute_grouping(normalize_event(raw, event_id="a" * 32, now=timezone.now()).data)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://cdn.example.com/static/js/main.3f2a1b.js?v=12#x", "/static/js/main.js"),
        ("/assets/index-DiwrgTda.js", "/assets/index.js"),
        ("app:///src/App.tsx", "/src/App.tsx"),
        ("chunk.4f9a8c7d.chunk.js", "chunk.chunk.js"),
        ("react-dom.production.min.js", "react-dom.production.min.js"),
        ("app/views.py", "app/views.py"),
    ],
)
def test_normalize_filename(raw, expected):
    assert normalize_filename(raw) == expected


def test_same_error_different_lines_same_issue(send_event, project):
    send_event(exception_event(frames=frames([10, 20])))
    send_event(exception_event(frames=frames([11, 99]), value="boom"))
    assert Issue.objects.filter(project=project).count() == 1
    issue = Issue.objects.get(project=project)
    assert issue.times_seen == 2
    assert Event.objects.filter(issue=issue).count() == 2


def test_hashed_bundle_names_group_together(send_event, project):
    send_event(
        exception_event("TypeError", "x is undefined", frames=frames([1, 5], "https://a.com/assets/index-DiwrgTda.js"))
    )
    send_event(
        exception_event("TypeError", "x is undefined", frames=frames([1, 9], "https://b.com/assets/index-B7xk2LpQ.js"))
    )
    assert Issue.objects.filter(project=project).count() == 1


def test_different_function_different_issue(send_event, project):
    send_event(exception_event(frames=frames([10, 20])))
    other = frames([10, 20])
    other[-1]["function"] = "detail"
    send_event(exception_event(frames=other))
    assert Issue.objects.filter(project=project).count() == 2


def test_only_in_app_frames_count_when_present():
    base = exception_event(frames=frames([10, 20]))
    changed = exception_event(frames=frames([10, 20]))
    changed["exception"]["values"][0]["stacktrace"]["frames"][0]["function"] = "other_library_fn"
    assert group(base).hash == group(changed).hash


def test_no_frames_groups_by_type_and_value():
    a = group(exception_event("ValueError", "a", frames=[]))
    b = group(exception_event("ValueError", "b", frames=[]))
    a2 = group(exception_event("ValueError", "a", frames=[]))
    assert a.hash != b.hash
    assert a.hash == a2.hash


def test_custom_fingerprint_with_default(send_event, project):
    send_event(exception_event(fingerprint=["{{ default }}", "tenant-a"]))
    send_event(exception_event(fingerprint=["{{default}}", "tenant-a"]))
    send_event(exception_event(fingerprint=["{{ default }}", "tenant-b"]))
    send_event(exception_event())
    send_event(exception_event(fingerprint=["{{ default }}"]))
    issues = Issue.objects.filter(project=project)
    assert issues.count() == 3
    assert sorted(i.times_seen for i in issues) == [1, 2, 2]


def test_custom_fingerprint_replaces_default(send_event, project):
    send_event(exception_event("KeyError", "a", fingerprint=["database-down"]))
    send_event(exception_event("ValueError", "b", fingerprint=["database-down"]))
    assert Issue.objects.filter(project=project).count() == 1
    event = Event.objects.first()
    assert event.data["fingerprint"] == ["database-down"]


def test_messages_group_by_template(send_event, project):
    send_event({"logentry": {"message": "User %s failed", "params": ["ana"]}, "level": "warning"})
    send_event({"logentry": {"message": "User %s failed", "params": ["luis"]}, "level": "warning"})
    send_event({"message": "Something else"})
    send_event({"message": "Something else"})
    issues = Issue.objects.filter(project=project).order_by("short_id")
    assert [i.times_seen for i in issues] == [2, 2]
    assert issues[0].title == "User ana failed"
    assert issues[0].level == "warning"
    assert issues[1].title == "Something else"


def test_title_and_culprit():
    raw = exception_event(
        "ValueError",
        "first line\nsecond line",
        frames=[
            {"module": "app.views", "function": "index", "in_app": True},
            {"module": "app.utils", "function": "helper", "in_app": True},
            {"module": "lib.x", "function": "inner", "in_app": False},
        ],
    )
    result = group(raw)
    assert result.title == "ValueError: first line"
    assert result.culprit == "app.utils in helper"
    assert result.metadata["type"] == "ValueError"
    assert result.metadata["function"] == "helper"

    raw["transaction"] = "/api/orders/{id}"
    assert group(raw).culprit == "/api/orders/{id}"


def test_title_uses_last_exception_value():
    raw = {
        "exception": {
            "values": [
                {"type": "KeyError", "value": "inner cause"},
                {"type": "RuntimeError", "value": "outer"},
            ]
        }
    }
    assert group(raw).title == "RuntimeError: outer"


def test_bare_exception_list_and_unlabeled():
    assert group({"exception": [{"type": "OSError", "value": "x"}]}).title == "OSError: x"
    assert group({}).title == "<unlabeled event>"


def test_thread_stacktrace_used_when_exception_has_none():
    raw = {
        "exception": {"values": [{"type": "Crash", "value": "segv"}]},
        "threads": {
            "values": [
                {"id": 1, "crashed": False, "stacktrace": {"frames": [{"function": "idle", "module": "m"}]}},
                {
                    "id": 2,
                    "crashed": True,
                    "stacktrace": {"frames": [{"function": "boom", "module": "core", "in_app": True}]},
                },
            ]
        },
    }
    result = group(raw)
    assert result.culprit == "core in boom"


def _reasons(issue):
    return [n.payload.get("reasons") for n in Notification.objects.filter(issue=issue).order_by("id")]


def test_regression_reopens_and_notifies(send_event, project, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    issue = Issue.objects.get(project=project)
    assert _reasons(issue) == [["first_seen"]]
    issue.status = IssueStatus.RESOLVED
    issue.save()
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    issue.refresh_from_db()
    assert issue.status == IssueStatus.UNRESOLVED
    assert issue.resolved_at is None
    assert _reasons(issue) == [["first_seen"], ["regression"]]


def test_ignored_issue_counts_without_notifying(send_event, project, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    issue = Issue.objects.get(project=project)
    issue.status = IssueStatus.IGNORED
    issue.save()
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    issue.refresh_from_db()
    assert issue.status == IssueStatus.IGNORED
    assert issue.times_seen == 2
    assert _reasons(issue) == [["first_seen"]]  # only the new-issue one


def test_disabled_rules_do_not_notify(send_event, project, django_capture_on_commit_callbacks):
    project.alert_rules.update(enabled=False)
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    issue = Issue.objects.get()
    issue.status = IssueStatus.RESOLVED
    issue.save()
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    assert not Notification.objects.exists()


def test_duplicate_event_id_is_ignored(send_event, project):
    event = exception_event()
    assert send_event(event) == event["event_id"]
    assert send_event(dict(event)) == event["event_id"]
    assert Event.objects.filter(project=project).count() == 1
    assert Issue.objects.get(project=project).times_seen == 1


def test_short_ids_are_sequential(send_event, project):
    for name in ("A", "B", "C"):
        send_event(exception_event(name, "x", frames=[]))
    assert list(Issue.objects.filter(project=project).order_by("short_id").values_list("short_id", flat=True)) == [
        1,
        2,
        3,
    ]
    project.refresh_from_db()
    assert project.issue_counter == 3


def test_issue_releases_and_seen_window(send_event, project):
    import time

    now = time.time()
    send_event(exception_event(release="1.0", timestamp=now - 3600))
    send_event(exception_event(release="1.1", timestamp=now - 7200))
    send_event(exception_event(release="1.2", timestamp=now - 60, level="warning"))
    issue = Issue.objects.get(project=project)
    assert issue.first_release == "1.0"
    assert issue.last_release == "1.2"
    assert issue.level == "warning"
    assert issue.first_seen.timestamp() == pytest.approx(now - 7200, abs=1)
    assert issue.last_seen.timestamp() == pytest.approx(now - 60, abs=1)
