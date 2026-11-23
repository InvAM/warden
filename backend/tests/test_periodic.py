from django.core.management import call_command

from warden import periodic


def test_run_due_respects_intervals(monkeypatch):
    monkeypatch.setattr(periodic, "_jobs", {})
    calls = []
    periodic.register_periodic("fast", lambda: calls.append("fast"), every_seconds=10)
    periodic.register_periodic("slow", lambda: calls.append("slow"), every_seconds=100)
    assert periodic.run_due(now=1000) == ["fast", "slow"]
    assert periodic.run_due(now=1005) == []
    assert periodic.run_due(now=1010) == ["fast"]
    assert periodic.run_due(now=1100) == ["fast", "slow"]
    assert calls == ["fast", "slow", "fast", "fast", "slow"]


def test_failing_job_does_not_stop_others(monkeypatch):
    monkeypatch.setattr(periodic, "_jobs", {})
    calls = []
    periodic.register_periodic("boom", lambda: 1 / 0, every_seconds=1)
    periodic.register_periodic("ok", lambda: calls.append("ok"), every_seconds=1)
    assert periodic.run_due(now=1) == ["boom", "ok"]
    assert calls == ["ok"]


def test_worker_once_runs_periodic_jobs(monkeypatch, db, capsys):
    monkeypatch.setattr(periodic, "_jobs", {})
    calls = []
    periodic.register_periodic("demo", lambda: calls.append(1), every_seconds=60)
    call_command("warden_worker", "--once")
    assert calls == [1]
    assert "periodic jobs run: demo" in capsys.readouterr().out
