"""Helpers for the warden-agent tests (`agent/warden_agent.py`, loaded by path: it is not a backend package)."""

import gzip
import importlib.util
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"
AGENT_PATH = AGENT_DIR / "warden_agent.py"
KEY = "0123456789abcdef0123456789abcdef"


def load_agent():
    module = sys.modules.get("warden_agent")
    if module is None:
        spec = importlib.util.spec_from_file_location("warden_agent", AGENT_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules["warden_agent"] = module  # dataclasses resolve annotations through sys.modules
        spec.loader.exec_module(module)
    return module


wa = load_agent()


class FakeWarden:
    """A tiny Loki push endpoint: records every request; `script` holds the responses to give first."""

    def __init__(self):
        self.requests: list[dict] = []
        self.script: list[tuple[int, dict]] = []
        # Responses by path, used before `script` (e.g. a Warden without the metrics endpoint).
        self.by_path: dict[str, list[tuple[int, dict]]] = {}
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                with owner.lock:
                    if owner.by_path.get(self.path):
                        status, headers = owner.by_path[self.path].pop(0)
                    else:
                        status, headers = owner.script.pop(0) if owner.script else (204, {})
                    owner.requests.append(
                        {
                            "path": self.path,
                            "headers": dict(self.headers),
                            "json": json.loads(body),
                            "status": status,
                            "at": time.monotonic(),
                        }
                    )
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                payload = b"" if status == 204 else json.dumps({"detail": f"respuesta {status}"}).encode()
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def accepted(self) -> list[dict]:
        with self.lock:
            return [r for r in self.requests if 200 <= r["status"] < 300]

    def lines(self, accepted_only: bool = True) -> list[tuple[dict, str, dict]]:
        out = []
        with self.lock:
            requests = list(self.requests)
        for request in requests:
            if accepted_only and not 200 <= request["status"] < 300:
                continue
            for stream in request["json"].get("streams", []):
                for value in stream["values"]:
                    out.append((stream["stream"], value[1], value[2] if len(value) > 2 else {}))
        return out

    def texts(self) -> list[str]:
        return [line for _, line, _ in self.lines()]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def config(tmp_path, url: str, sources: list[dict], delivery: dict | None = None, **top):
    """An AgentConfig with fast timings for tests."""
    data = {
        "url": url,
        "state_dir": str(tmp_path / "state"),
        "poll_interval": 0.05,
        "labels": {"host": "test-host", "env": "qa"},
        "delivery": {
            "batch_max_wait": 0.05,
            "backoff_base": 0.01,
            "backoff_max": 0.05,
            "timeout": 5,
            **(delivery or {}),
        },
        "files": {"rotate_wait": 0.0, "glob_interval": 0.05},
        # Metrics have their own tests (test_agent_metrics.py); log tests only see log pushes.
        "metrics": {"enabled": False},
        "projects": [{"name": "tienda", "project_id": 7, "public_key": KEY, "sources": sources}],
        **top,
    }
    return wa.parse_config(data)


def run_once(cfg) -> int:
    return wa.Agent(cfg, once=True).run()


def pipeline(cfg, once: bool = False):
    """A pipeline whose sources can be polled by hand (shipper not started)."""
    import os

    os.makedirs(cfg.state_dir, exist_ok=True)
    state = wa.State(os.path.join(cfg.state_dir, "state.json"))
    pipe = wa.Pipeline(cfg.projects[0], cfg, state, once, [p.public_key for p in cfg.projects])
    for source in pipe.sources:
        source.start(once)
    return pipe, state


def texts(records) -> list[str]:
    return [r.line for r in records if r.line is not None]


def poll_all(source, now: float, rounds: int = 3) -> list:
    records = []
    for i in range(rounds):
        got, _ = source.poll(now + i * 0.001)
        records.extend(got)
    return records


FAKE_JOURNALCTL = r"""
import json, sys, time
entries_path, argv_log = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
with open(argv_log, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\n")
after = next((a.split("=", 1)[1] for a in args if a.startswith("--after-cursor=")), None)
units = [a.split("=", 1)[1] for a in args if a.startswith("--unit=")]
limit = next((int(a.split("=", 1)[1]) for a in args if a.startswith("--lines=") and a != "--lines=all"), None)
with open(entries_path, encoding="utf-8") as fh:
    entries = [json.loads(line) for line in fh if line.strip()]
if after:
    cursors = [e["__CURSOR"] for e in entries]
    entries = entries[cursors.index(after) + 1:] if after in cursors else entries
entries = [e for e in entries if not units or e.get("_SYSTEMD_UNIT") in units or e.get("UNIT") in units]
if limit is not None:
    entries = entries[-limit:] if limit else []
for entry in entries:
    sys.stdout.write(json.dumps(entry) + "\n")
sys.stdout.flush()
if "--follow" in args:
    time.sleep(3600)
"""


def fake_journalctl(tmp_path, entries: list[dict]) -> tuple[list[str], Path, Path]:
    script = tmp_path / "fake_journalctl.py"
    script.write_text(FAKE_JOURNALCTL, encoding="utf-8")
    data = tmp_path / "journal.jsonl"
    data.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    argv_log = tmp_path / "journalctl-argv.jsonl"
    return [sys.executable, str(script), str(data), str(argv_log)], data, argv_log


def journal_entry(n: int, message, unit: str = "warden-web.service", priority: int = 6, **extra) -> dict:
    return {
        "__CURSOR": f"s=abc;i={n}",
        "__REALTIME_TIMESTAMP": str(1_761_664_979_000_000 + n),
        "PRIORITY": str(priority),
        "_SYSTEMD_UNIT": unit,
        "MESSAGE": message,
        **extra,
    }
