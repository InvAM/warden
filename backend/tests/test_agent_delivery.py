"""warden-agent delivery: batching, gzip push with Basic auth, retries/backoff, drops, spool, state across restarts."""

import base64
import os
import threading
import time

import pytest

from .agent_support import KEY, FakeWarden, config, run_once, wa


@pytest.fixture
def warden():
    server = FakeWarden()
    yield server
    server.close()


def write_lines(path, lines, mode="a"):
    with open(path, mode, encoding="utf-8", newline="") as fh:
        fh.write("".join(f"{line}\n" for line in lines))


def file_source(path, **extra):
    return {"type": "file", "name": "app", "paths": [str(path)], "from_beginning": True, **extra}


def test_batches_by_line_count_gzip_and_basic_auth(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, [f"línea {i}" for i in range(7)])
    cfg = config(tmp_path, warden.url, [file_source(log, labels={"app": "tienda"})], {"batch_max_lines": 3})
    assert run_once(cfg) == 0
    requests = warden.accepted()
    assert [sum(len(s["values"]) for s in r["json"]["streams"]) for r in requests] == [3, 3, 1]
    first = requests[0]
    assert first["path"] == "/loki/api/v1/push"
    assert first["headers"]["Content-Encoding"] == "gzip"
    assert first["headers"]["Content-Type"] == "application/json"
    assert first["headers"]["Authorization"] == "Basic " + base64.b64encode(f"7:{KEY}".encode()).decode()
    assert first["headers"]["User-Agent"] == f"warden-agent/{wa.__version__}"
    labels, line, meta = warden.lines()[0]
    assert labels == {"host": "test-host", "env": "qa", "app": "tienda", "source": "app"}
    assert line == "línea 0" and meta == {"filename": str(log)}
    timestamps = [int(v[0]) for r in requests for s in r["json"]["streams"] for v in s["values"]]
    assert timestamps == sorted(timestamps) and len(set(timestamps)) == 7  # ordered and unique per stream


def test_batches_by_bytes(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["x" * 600 for _ in range(6)])
    cfg = config(tmp_path, warden.url, [file_source(log)], {"batch_max_bytes": 1500})
    assert run_once(cfg) == 0
    sizes = [sum(len(s["values"]) for s in r["json"]["streams"]) for r in warden.accepted()]
    assert sizes == [3, 3]


def test_batches_by_time_in_daemon_mode(tmp_path, warden):
    log = tmp_path / "app.log"
    log.write_bytes(b"")
    cfg = config(tmp_path, warden.url, [file_source(log)], {"batch_max_wait": 0.3, "batch_max_lines": 1000})
    agent = wa.Agent(cfg)
    thread = threading.Thread(target=agent.run)
    thread.start()
    try:
        time.sleep(0.3)
        write_lines(log, ["uno", "dos"])
        deadline = time.monotonic() + 10
        while not warden.accepted() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert warden.texts() == ["uno", "dos"]
        assert len(warden.accepted()) == 1  # both lines waited for the same time-based batch
    finally:
        agent.request_stop()
        thread.join(15)
    assert not thread.is_alive()


def test_retry_after_on_429(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["uno"])
    warden.script = [(429, {"Retry-After": "1"})]
    cfg = config(tmp_path, warden.url, [file_source(log)], {"spool": False})
    assert run_once(cfg) == 0
    assert [r["status"] for r in warden.requests] == [429, 204]
    assert warden.requests[1]["at"] - warden.requests[0]["at"] >= 0.9  # honoured Retry-After, not the 10 ms backoff
    assert warden.texts() == ["uno"]


def test_500_then_ok_with_exponential_backoff(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["uno", "dos"])
    warden.script = [(500, {}), (503, {}), (502, {})]
    cfg = config(tmp_path, warden.url, [file_source(log)], {"spool": False, "backoff_base": 0.1, "backoff_max": 1})
    agent = wa.Agent(cfg, once=True)
    assert agent.run() == 0
    assert [r["status"] for r in warden.requests] == [500, 503, 502, 204]
    gaps = [b["at"] - a["at"] for a, b in zip(warden.requests, warden.requests[1:], strict=False)]
    assert gaps[0] >= 0.04 and gaps[2] >= 0.19  # 0.1·2^(n-1) with jitter in [d/2, d]
    assert warden.texts() == ["uno", "dos"]
    assert agent.pipelines[0].stats.snapshot()["retries"] == 3


def test_400_is_dropped_not_retried(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["rechazada"])
    warden.script = [(400, {})]
    cfg = config(tmp_path, warden.url, [file_source(log)])
    agent = wa.Agent(cfg, once=True)
    assert agent.run() == 0
    assert [r["status"] for r in warden.requests] == [400]
    assert agent.pipelines[0].stats.snapshot()["rejected"] == 1
    write_lines(log, ["siguiente"])
    assert run_once(cfg) == 0  # the rejected batch's position was confirmed: it is not sent again
    assert warden.texts() == ["siguiente"]


def test_state_persists_across_restarts_without_duplicates(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["uno", "dos", "tres"])
    cfg = config(tmp_path, warden.url, [file_source(log)])
    assert run_once(cfg) == 0
    write_lines(log, ["cuatro", "cinco"])
    assert run_once(cfg) == 0
    assert run_once(cfg) == 0
    assert warden.texts() == ["uno", "dos", "tres", "cuatro", "cinco"]
    saved = wa.State(os.path.join(cfg.state_dir, "state.json")).file("tienda/app", str(log))
    assert saved["offset"] == log.stat().st_size and saved["ino"] == os.stat(log).st_ino


def test_outage_without_spool_keeps_position_so_nothing_is_lost(tmp_path):
    log = tmp_path / "app.log"
    write_lines(log, ["uno", "dos"])
    down = FakeWarden()
    url = down.url
    down.close()  # nothing listens there now: network errors
    cfg = config(tmp_path, url, [file_source(log)], {"spool": False, "once_max_attempts": 2})
    assert run_once(cfg) == 1
    assert wa.State(os.path.join(cfg.state_dir, "state.json")).file("tienda/app", str(log)) is None
    up = FakeWarden()
    try:
        write_lines(log, ["tres"])
        cfg = config(tmp_path, up.url, [file_source(log)], {"spool": False})
        assert run_once(cfg) == 0
        assert up.texts() == ["uno", "dos", "tres"]
    finally:
        up.close()


def test_outage_with_spool_then_recovery_sends_spool_first(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["uno", "dos"])
    warden.script = [(503, {})] * 2
    cfg = config(tmp_path, warden.url, [file_source(log)], {"once_max_attempts": 2})
    assert run_once(cfg) == 1  # gave up for now, but the batch is safe on disk
    spool_dir = os.path.join(cfg.state_dir, "spool", "tienda")
    assert len(os.listdir(spool_dir)) == 1
    assert warden.texts() == []
    write_lines(log, ["tres"])
    assert run_once(cfg) == 0
    assert warden.texts() == ["uno", "dos", "tres"]  # spool (older) first, then the new lines
    assert os.listdir(spool_dir) == []


def test_spool_is_bounded_and_drops_oldest(tmp_path):
    stats = wa.Stats()
    spool = wa.Spool(str(tmp_path / "spool"), 3000, stats)
    for i in range(5):
        assert spool.put(os.urandom(1000), lines=10 + i)
    assert spool.total <= 3000 and len(spool) == 3
    assert stats.snapshot()["dropped"] == 10 + 11
    head, lines = spool.head()
    assert lines == 12
    spool.remove(head)
    assert len(spool) == 2
    reopened = wa.Spool(str(tmp_path / "spool"), 1500, wa.Stats())  # survives restarts, re-applies the bound
    assert len(reopened) == 1 and reopened.head()[1] == 14
    assert not spool.put(os.urandom(4000), lines=1)  # a batch larger than the whole spool is dropped


def test_memory_queue_overflows_to_spool_while_warden_is_down(tmp_path, warden):
    log = tmp_path / "app.log"
    log.write_bytes(b"")
    warden.script = [(503, {})] * 1000
    cfg = config(
        tmp_path,
        warden.url,
        [file_source(log)],
        {"batch_max_lines": 10, "queue_max_mb": 0.001, "backoff_base": 0.5, "backoff_max": 0.5},
    )
    agent = wa.Agent(cfg)
    thread = threading.Thread(target=agent.run)
    thread.start()
    try:
        time.sleep(0.3)
        write_lines(log, [f"línea {i:04d} " + "z" * 200 for i in range(200)])
        spool_dir = os.path.join(cfg.state_dir, "spool", "tienda")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if os.path.isdir(spool_dir) and len(os.listdir(spool_dir)) >= 15:
                break
            time.sleep(0.05)
        assert len(os.listdir(spool_dir)) >= 15  # memory stayed bounded; batches went to disk
        warden.script = []
    finally:
        agent.request_stop()
        thread.join(20)
    assert not thread.is_alive()
    # After recovery every line arrives exactly once, in order.
    assert run_once(config(tmp_path, warden.url, [file_source(log)], {"batch_max_lines": 10})) == 0
    assert warden.texts() == [f"línea {i:04d} " + "z" * 200 for i in range(200)]


def test_graceful_shutdown_flushes_pending_batch(tmp_path, warden):
    log = tmp_path / "app.log"
    log.write_bytes(b"")
    cfg = config(tmp_path, warden.url, [file_source(log)], {"batch_max_wait": 60})
    agent = wa.Agent(cfg)
    thread = threading.Thread(target=agent.run)
    thread.start()
    time.sleep(0.3)
    write_lines(log, ["antes de apagar"])
    time.sleep(0.4)
    assert warden.texts() == []  # still waiting for batch_max_wait
    agent.request_stop()  # what SIGTERM does
    thread.join(15)
    assert warden.texts() == ["antes de apagar"]
    write_lines(log, ["después"])
    assert run_once(cfg) == 0
    assert warden.texts() == ["antes de apagar", "después"]


def test_commit_tracker_applies_in_batch_order():
    applied = []
    tracker = wa.CommitTracker(applied.append)
    seqs = [tracker.new_seq() for _ in range(3)]
    tracker.done(seqs[1], {"b": 2})
    tracker.done(seqs[2], {"c": 3})
    assert applied == []  # batch 1 is still in flight
    tracker.done(seqs[0], {"a": 1})
    assert applied == [{"a": 1}, {"b": 2}, {"c": 3}]


def test_retry_after_parsing():
    assert wa.parse_retry_after("7") == 7.0
    assert wa.parse_retry_after(None) is None
    assert wa.parse_retry_after("mañana") is None
    future = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 30))
    assert 25 <= wa.parse_retry_after(future) <= 31
    assert wa.retryable(None) and wa.retryable(429) and wa.retryable(503)
    assert not wa.retryable(400) and not wa.retryable(401) and not wa.retryable(413)


def test_redirect_is_reported_not_followed(tmp_path, warden):
    log = tmp_path / "app.log"
    write_lines(log, ["uno"])
    warden.script = [(301, {"Location": "https://otra/loki/api/v1/push"})]
    agent = wa.Agent(config(tmp_path, warden.url, [file_source(log)]), once=True)
    assert agent.run() == 0
    assert agent.pipelines[0].stats.snapshot()["rejected"] == 1
    assert len(warden.requests) == 1


def test_second_agent_on_same_state_dir_refuses_to_start(tmp_path, warden):
    if os.name != "posix":
        pytest.skip("flock is POSIX-only")
    log = tmp_path / "app.log"
    log.write_bytes(b"")
    cfg = config(tmp_path, warden.url, [file_source(log)])
    first = wa.Agent(cfg)
    thread = threading.Thread(target=first.run)
    thread.start()
    try:
        time.sleep(0.3)
        assert wa.Agent(cfg, once=True).run() == 1
    finally:
        first.request_stop()
        thread.join(15)
