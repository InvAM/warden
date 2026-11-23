"""Helpers for the servers feature tests: warden-agent metrics payloads and the push request."""

import base64
import gzip
import json

import pytest
from django.utils import timezone


def basic(project, key) -> str:
    return "Basic " + base64.b64encode(f"{project.pk}:{key.public_key}".encode()).decode()


def host_block(name="qa-ec2", **extra) -> dict:
    return {
        "name": name,
        "hostname": "ip-10-0-0-1",
        "os": "Debian GNU/Linux 13 (trixie)",
        "kernel": "6.12.48",
        "cpuCount": 2,
        "memTotal": 4_000_000_000,
        "bootTime": 1_761_000_000,
        "labels": {"env": "qa"},
        "agentVersion": "1.1.0",
        **extra,
    }


def host_sample(ts=None, cpu=20.0, mem=50.0, disk=40.0, **extra) -> dict:
    return {
        "kind": "host",
        "ts": ts if ts is not None else timezone.now().timestamp(),
        "cpu": {"percent": cpu, "user": cpu - 5, "system": 5.0, "iowait": 0.5, "steal": 0.0},
        "cpuCount": 2,
        "load": [0.5, 0.4, 0.3],
        "memory": {
            "total": 4_000_000_000,
            "available": 2_000_000_000,
            "used": 2_000_000_000,
            "usedPercent": mem,
            "swapTotal": 0,
            "swapUsed": 0,
            "swapUsedPercent": 0.0,
        },
        "mounts": [
            {
                "mount": "/",
                "fstype": "ext4",
                "total": 100,
                "used": 40,
                "free": 60,
                "usedPercent": disk,
                "inodesUsedPercent": 1,
            }
        ],
        "disks": [{"device": "nvme0n1", "readBps": 1000.0, "writeBps": 2000.0, "util": 3.0}],
        "net": [{"iface": "ens5", "rxBps": 500.0, "txBps": 700.0, "errors": 0, "drops": 0}],
        "uptime": 1000,
        "processes": {"total": 150, "running": 2, "blocked": 0},
        "fds": {"used": 1500, "max": 100000, "usedPercent": 1.5},
        **extra,
    }


def unit(name="tienda-web.service", active="active", cpu=2.5, memory=100_000_000, restarts=0, started=1_761_000_100):
    return {
        "name": name,
        "load": "loaded",
        "active": active,
        "sub": "running" if active == "active" else "failed",
        "restarts": restarts,
        "startedAt": started,
        "cpu": cpu,
        "cpuCores": 0.05,
        "memory": memory,
        "memoryPeak": memory * 2,
        "ioReadBps": 10.0,
        "ioWriteBps": 20.0,
        "pids": 4,
    }


def project_sample(ts=None, units=None, paths=None, databases=None) -> dict:
    return {
        "kind": "project",
        "ts": ts if ts is not None else timezone.now().timestamp(),
        "units": units if units is not None else [unit(), unit("tienda-worker.service", cpu=1.0, memory=50_000_000)],
        "paths": paths
        if paths is not None
        else [{"path": "/var/www/html/tienda", "bytes": 5_000_000, "files": 120, "partial": False, "at": 1}],
        "databases": databases if databases is not None else [],
    }


def nginx_sample(ts=None, requests=100, s5xx=0, vhost="tienda.example.com", p95=80.0) -> dict:
    minute = int((ts if ts is not None else timezone.now().timestamp()) // 60 * 60)
    return {
        "kind": "nginx",
        "ts": minute,
        "vhost": vhost,
        "requests": requests,
        "status": {"2xx": requests - s5xx, "3xx": 0, "4xx": 0, "5xx": s5xx},
        "bytes": requests * 100,
        "latency": {"p50": 20.0, "p95": p95, "max": 300.0},
    }


def body(samples, host=None) -> dict:
    return {"agent": {"name": "warden-agent", "version": "1.1.0"}, "host": host or host_block(), "samples": samples}


@pytest.fixture
def send_metrics(client, project, project_key):
    """POST to /agent/v1/metrics (gzip JSON, Basic auth with the project's id and public key)."""

    def _post(payload, *, auth=True, compress=True, target_project=None, key=None):
        raw = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
        extra = {}
        if compress:
            raw = gzip.compress(raw)
            extra["HTTP_CONTENT_ENCODING"] = "gzip"
        if auth is True:
            extra["HTTP_AUTHORIZATION"] = basic(target_project or project, key or project_key)
        elif auth:
            extra["HTTP_AUTHORIZATION"] = auth
        return client.post("/agent/v1/metrics", data=raw, content_type="application/json", **extra)

    return _post
