"""warden-agent metrics: /proc and cgroup collectors (on a fixture tree), systemctl / psql parsing, nginx per-minute
counters, folder sizes, config, and delivery to `/agent/v1/metrics` (`--once`, 404 pause, `--check`)."""

import base64
import io
import os
import sys
import time

import pytest

from .agent_support import KEY, FakeWarden, config, run_once, wa

STAT = """cpu  {user} 0 {system} {idle} {iowait} 0 0 {steal} 0 0
cpu0 1 0 1 1 0 0 0 0 0 0
cpu1 1 0 1 1 0 0 0 0 0 0
intr 1
procs_running 3
procs_blocked 1
"""
MEMINFO = """MemTotal:        4000000 kB
MemFree:          500000 kB
MemAvailable:    1000000 kB
Buffers:           10000 kB
Cached:           200000 kB
SwapTotal:       1000000 kB
SwapFree:         750000 kB
"""
DISKSTATS = """ 259 0 nvme0n1 100 0 {rs} 10 200 0 {ws} 20 0 {busy} 30 0 0 0 0
 259 1 nvme0n1p1 90 0 1000 10 190 0 2000 20 0 300 30 0 0 0 0
   7 0 loop0 5 0 40 1 0 0 0 0 0 4 1 0 0 0 0
"""
NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier
    lo: 999 1 0 0 0 0 0 0 999 1 0 0 0 0 0 0
  ens5: {rx} 10 {err} 0 0 0 0 0 {tx} 10 0 0 0 0 0 0
vethab12: 5 1 0 0 0 0 0 0 5 1 0 0 0 0 0 0
"""


def write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def root(tmp_path):
    """A fake `/`: /proc, /sys (cgroup v2 with one unit), /etc/os-release. Mount `/` is this folder itself."""
    base = tmp_path / "root"
    write(base / "proc" / "stat", STAT.format(user=1000, system=500, idle=8000, iowait=100, steal=0))
    write(base / "proc" / "meminfo", MEMINFO)
    write(base / "proc" / "loadavg", "0.50 0.40 0.30 2/300 4242\n")
    write(base / "proc" / "uptime", "1000.00 1800.00\n")
    write(
        base / "proc" / "mounts",
        "/dev/nvme0n1p1 / ext4 rw,relatime 0 0\n"
        "proc /proc proc rw 0 0\n"
        "tmpfs /run tmpfs rw 0 0\n"
        "overlay /var/lib/docker/overlay2/x/merged overlay rw 0 0\n"
        "/dev/nvme0n1p1 /srv/bind ext4 rw 0 0\n"
        "/dev/loop3 /snap/core/1 squashfs ro 0 0\n",
    )
    write(base / "proc" / "diskstats", DISKSTATS.format(rs=2000, ws=4000, busy=1000))
    write(base / "proc" / "net" / "dev", NETDEV.format(rx=10_000, tx=20_000, err=1))
    write(base / "proc" / "sys" / "fs" / "file-nr", "1500\t0\t100000\n")
    write(base / "proc" / "sys" / "kernel" / "osrelease", "6.12.48+deb13-cloud-amd64\n")
    for pid in ("1", "42", "4242"):
        (base / "proc" / pid).mkdir()
    (base / "proc" / "self").mkdir()
    (base / "sys" / "block" / "nvme0n1").mkdir(parents=True)
    write(base / "etc" / "os-release", 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nID=debian\n')
    cgroup = base / "sys" / "fs" / "cgroup"
    write(cgroup / "cgroup.controllers", "cpu io memory pids\n")
    unit = cgroup / "system.slice" / "tienda-web.service"
    write(unit / "cpu.stat", "usage_usec 1000000\nuser_usec 800000\nsystem_usec 200000\n")
    write(unit / "memory.current", "104857600\n")
    write(unit / "memory.peak", "209715200\n")
    write(unit / "io.stat", "259:0 rbytes=1000 wbytes=2000 rios=1 wios=2\n8:0 rbytes=0 wbytes=500\n")
    write(unit / "pids.current", "5\n")
    (cgroup / "system.slice" / "tienda-worker.service").mkdir()
    write(cgroup / "system.slice" / "tienda-worker.service" / "memory.current", "1048576\n")
    write(cgroup / "system.slice" / "otra-web.service" / "memory.current", "1\n")
    return base


def metrics_cfg(root, **extra):
    return wa.MetricsConfig(root=str(root), **extra)


# --- host ------------------------------------------------------------------------------------------------


def test_host_sample_rates_need_two_readings(root):
    host = wa.HostCollector(metrics_cfg(root))
    first = host.sample(100.0, 1_761_000_000.0)
    assert first["cpu"] is None
    assert first["disks"] == [{"device": "nvme0n1", "readBps": None, "writeBps": None, "util": None}]
    assert first["cpuCount"] == 2
    assert first["load"] == [0.5, 0.4, 0.3]
    assert first["memory"] == {
        "total": 4_096_000_000,
        "available": 1_024_000_000,
        "used": 3_072_000_000,
        "usedPercent": 75.0,
        "swapTotal": 1_024_000_000,
        "swapUsed": 256_000_000,
        "swapUsedPercent": 25.0,
    }
    assert first["processes"] == {"total": 3, "running": 3, "blocked": 1}
    assert first["fds"] == {"used": 1500, "max": 100000, "usedPercent": 1.5}
    assert first["uptime"] == 1000

    # 10 s later: +600 user, +200 system, +1000 idle, +100 iowait, +100 steal (2000 jiffies in total).
    write(root / "proc" / "stat", STAT.format(user=1600, system=700, idle=9000, iowait=200, steal=100))
    write(root / "proc" / "diskstats", DISKSTATS.format(rs=2000 + 20480, ws=4000 + 40960, busy=1000 + 2500))
    write(root / "proc" / "net" / "dev", NETDEV.format(rx=10_000 + 50_000, tx=20_000 + 100_000, err=4))
    second = host.sample(110.0, 1_761_000_010.0)
    assert second["cpu"] == {"percent": 45.0, "user": 30.0, "system": 10.0, "iowait": 5.0, "steal": 5.0}
    assert second["disks"] == [{"device": "nvme0n1", "readBps": 1048576.0, "writeBps": 2097152.0, "util": 25.0}]
    assert second["net"] == [{"iface": "ens5", "rxBps": 5000.0, "txBps": 10000.0, "errors": 3, "drops": 0}]


def test_counter_reset_gives_no_rate(root):
    host = wa.HostCollector(metrics_cfg(root))
    host.sample(1.0, 1.0)
    write(root / "proc" / "net" / "dev", NETDEV.format(rx=5, tx=5, err=0))  # interface reset / reboot
    assert host.sample(2.0, 2.0)["net"][0] == {
        "iface": "ens5",
        "rxBps": None,
        "txBps": None,
        "errors": None,
        "drops": 0,
    }


def test_mounts_are_real_file_systems_once_per_device(root):
    mounts = wa.HostCollector(metrics_cfg(root)).mounts()
    assert [m["mount"] for m in mounts] == ["/"]  # proc, tmpfs, overlay, squashfs and the bind mount are skipped
    mount = mounts[0]
    assert mount["fstype"] == "ext4"
    assert mount["total"] > 0 and 0 <= mount["usedPercent"] <= 100
    assert mount["used"] + mount["free"] <= mount["total"]


def test_mount_names_are_unescaped(root):
    write(root / "proc" / "mounts", "/dev/sdb1 /mnt/mis\\040datos ext4 rw 0 0\n")
    (root / "mnt" / "mis datos").mkdir(parents=True)
    assert [m["mount"] for m in wa.HostCollector(metrics_cfg(root)).mounts()] == ["/mnt/mis datos"]


def test_host_info(root):
    info = wa.HostCollector(metrics_cfg(root)).info()
    assert info["os"] == "Debian GNU/Linux 13 (trixie)"
    assert info["kernel"] == "6.12.48+deb13-cloud-amd64"
    assert info["cpuCount"] == 2 and info["memTotal"] == 4_096_000_000
    assert abs(info["bootTime"] - (time.time() - 1000)) < 5


def test_missing_proc_does_not_crash(tmp_path):
    sample = wa.HostCollector(metrics_cfg(tmp_path / "nada")).sample(1.0, 1.0)
    assert sample["cpu"] is None and sample["memory"] is None and sample["mounts"] == [] and sample["load"] is None


# --- units (cgroup + systemctl) --------------------------------------------------------------------------

FAKE_SYSTEMCTL = r"""
import sys
units = sys.argv[sys.argv.index("--") + 1:]
blocks = []
for unit in units:
    if unit == "nope.service":
        blocks.append(f"Id={unit}\nLoadState=not-found\nActiveState=inactive\nSubState=dead\nNRestarts=0\n"
                      "ExecMainStartTimestampMonotonic=0")
    elif unit == "tienda-worker.service":
        blocks.append(f"Id={unit}\nLoadState=loaded\nActiveState=failed\nSubState=failed\nNRestarts=3\n"
                      "ExecMainStartTimestampMonotonic=0")
    else:
        blocks.append(f"Id={unit}\nLoadState=loaded\nActiveState=active\nSubState=running\nNRestarts=2\n"
                      "ExecMainStartTimestampMonotonic=400000000")
sys.stdout.write("\n\n".join(blocks) + "\n")
"""


@pytest.fixture
def systemctl(tmp_path):
    script = tmp_path / "fake_systemctl.py"
    script.write_text(FAKE_SYSTEMCTL, encoding="utf-8")
    return [sys.executable, str(script)]


def test_unit_states(systemctl):
    states, error = wa.unit_states(systemctl, ["tienda-web.service", "nope.service"])
    assert error is None
    assert states["tienda-web.service"]["ActiveState"] == "active"
    assert states["tienda-web.service"]["NRestarts"] == "2"
    assert states["nope.service"]["LoadState"] == "not-found"
    assert wa.unit_states(systemctl, []) == ({}, None)
    states, error = wa.unit_states(["no-existe-este-binario-xyz"], ["a.service"])
    assert states == {} and "systemctl" in error


def test_cgroup_expand_and_read(root):
    cgroup = wa.CgroupReader(str(root))
    assert cgroup.v2 and cgroup.available
    assert cgroup.expand(["tienda-*", "tienda-web", "nginx.service"]) == [
        "tienda-web.service",
        "tienda-worker.service",
        "nginx.service",
    ]
    usage = cgroup.read("tienda-web.service")
    assert usage == {
        "cpuUsec": 1_000_000,
        "memory": 104_857_600,
        "memoryPeak": 209_715_200,
        "ioRead": 1000,
        "ioWrite": 2500,
        "pids": 5,
    }
    assert cgroup.read("nginx.service") is None  # not running / no cgroup


def test_cgroup_v1(tmp_path):
    base = tmp_path / "sys" / "fs" / "cgroup"
    write(base / "cpuacct" / "system.slice" / "app.service" / "cpuacct.usage", "3000000000\n")
    write(base / "memory" / "system.slice" / "app.service" / "memory.usage_in_bytes", "2048\n")
    (base / "systemd" / "system.slice" / "app.service").mkdir(parents=True)
    cgroup = wa.CgroupReader(str(tmp_path))
    assert not cgroup.v2 and cgroup.available
    usage = cgroup.read("app.service")
    assert usage["cpuUsec"] == 3_000_000 and usage["memory"] == 2048 and usage["ioRead"] is None


def test_project_sample(root, systemctl):
    project = wa.ProjectConfig(
        "tienda",
        "http://w",
        7,
        KEY,
        {},
        [],
        wa.ProjectMetricsConfig(units=["tienda-*"], paths=[str(root / "etc")]),
    )
    mcfg = metrics_cfg(root, systemctl=systemctl)
    collector = wa.ProjectCollector(project, mcfg, wa.CgroupReader(str(root)))
    states, _ = wa.unit_states(systemctl, collector.units())
    wall = 1_761_000_000.0
    first = collector.sample(100.0, wall, states, 1000.0, 2, {})
    web = first["units"][0]
    assert web["name"] == "tienda-web.service" and web["active"] == "active" and web["restarts"] == 2
    assert web["startedAt"] == round(wall - 1000 + 400)  # boot + ExecMainStartTimestampMonotonic
    assert web["cpu"] is None and web["memory"] == 104_857_600 and web["pids"] == 5
    worker = first["units"][1]
    assert worker["active"] == "failed" and worker["restarts"] == 3 and worker["startedAt"] is None
    assert first["paths"][0]["path"] == str(root / "etc") and first["paths"][0]["bytes"] > 0

    # +0.5 s of CPU in 10 s on 2 CPUs = 0.05 cores = 2.5 % of the server.
    write(root / "sys" / "fs" / "cgroup" / "system.slice" / "tienda-web.service" / "cpu.stat", "usage_usec 1500000\n")
    write(
        root / "sys" / "fs" / "cgroup" / "system.slice" / "tienda-web.service" / "io.stat",
        "259:0 rbytes=11000 wbytes=2000\n",
    )
    second = collector.sample(110.0, wall + 10, states, 1010.0, 2, {})
    web = second["units"][0]
    assert web["cpu"] == 2.5 and web["cpuCores"] == 0.05
    assert web["ioReadBps"] == 1000.0
    assert web["ioWriteBps"] is None  # the counter went down (a device left): no rate


# --- folder sizes ------------------------------------------------------------------------------------------


def test_disk_usage_is_bounded_and_skips_symlinks(tmp_path):
    folder = tmp_path / "app"
    (folder / "media" / "deep").mkdir(parents=True)
    for i in range(30):
        (folder / "media" / f"f{i}.bin").write_bytes(b"x" * 1000)
    (folder / "media" / "deep" / "big.bin").write_bytes(b"y" * 5000)
    full = wa.disk_usage(str(folder), 10_000, 30)
    assert full["files"] == 31 and not full["partial"] and full["bytes"] >= 35_000
    capped = wa.disk_usage(str(folder), 5, 30)
    assert capped["partial"] and capped["files"] < 31
    missing = wa.disk_usage(str(tmp_path / "no-existe"), 10, 1)
    assert missing["bytes"] is None and missing["partial"]
    if hasattr(os, "symlink"):
        try:
            os.symlink(str(tmp_path), str(folder / "loop"))
        except OSError:
            return  # Windows without the symlink privilege
        again = wa.disk_usage(str(folder), 10_000, 30)
        assert again["files"] == 32  # the link counts as one entry, never followed


# --- postgres ----------------------------------------------------------------------------------------------

FAKE_PSQL = r"""
import sys
sql = sys.argv[sys.argv.index("-c") + 1]
if "'rota'" in sql:
    sys.stderr.write("psql: error: connection refused\n")
    sys.exit(2)
assert "-X" in sys.argv and "-A" in sys.argv and "-t" in sys.argv
sys.stdout.write("tienda\t52428800\t4\t1000\t10\t0\n")
"""


def test_postgres_stats(tmp_path):
    script = tmp_path / "fake_psql.py"
    script.write_text(FAKE_PSQL, encoding="utf-8")
    psql = [sys.executable, str(script)]
    stats, error = wa.postgres_stats(psql, ["tienda", "otra"])
    assert error is None
    assert stats == {"tienda": {"size": 52_428_800, "connections": 4, "commits": 1000, "rollbacks": 10, "deadlocks": 0}}
    stats, error = wa.postgres_stats(psql, ["rota"])
    assert stats == {} and "connection refused" in error


# --- nginx -------------------------------------------------------------------------------------------------


def nginx_line(when: str, status: int, size: int = 100, rt: str | None = "0.050", path: str = "/api") -> str:
    line = f'203.0.113.9 - - [{when}] "GET {path}?q=1 HTTP/1.1" {status} {size} "-" "curl/8"'
    return f"{line} rt={rt} urt=0.040" if rt is not None else line


def test_parse_nginx_request_time():
    assert wa.parse_nginx_combined(nginx_line("28/Oct/2026:10:00:00 -0500", 200))[0]["request_time"] == "0.050"
    bare = '1.2.3.4 - - [28/Oct/2026:10:00:00 -0500] "GET / HTTP/1.1" 200 5 "-" "Mozilla 1.234" 0.250'
    assert wa.parse_nginx_combined(bare)[0]["request_time"] == "0.250"  # the float in the user agent is ignored
    plain = '1.2.3.4 - - [28/Oct/2026:10:00:00 -0500] "GET / HTTP/1.1" 200 5 "-" "curl/8.0.123"'
    assert "request_time" not in wa.parse_nginx_combined(plain)[0]


def test_nginx_time():
    assert wa.nginx_time(nginx_line("28/Oct/2026:10:00:30 -0500", 200)) == 1_793_199_630.0
    assert wa.nginx_time("[28/Foo/2026:10:00:30 -0500]") is None
    assert wa.nginx_time("sin fecha") is None


def test_nginx_stats_per_minute_with_percentiles():
    stats = wa.NginxStats("tienda.example.com")
    base = wa.nginx_time(nginx_line("28/Oct/2026:10:00:00 -0500", 200))
    wall = base + 30
    for i in range(100):  # 10:00: 100 requests, 1..100 ms; 2 of them 5xx, 3 of them 4xx
        status = 502 if i < 2 else 404 if i < 5 else 200
        meta, _ = wa.parse_nginx_combined(nginx_line("28/Oct/2026:10:00:10 -0500", status, rt=f"{(i + 1) / 1000:.3f}"))
        stats.observe(meta, base + 10, wall)
    meta, _ = wa.parse_nginx_combined(nginx_line("28/Oct/2026:10:01:05 -0500", 301, size=0, rt=None))
    stats.observe(meta, base + 65, wall)
    stats.observe(meta, base - 3600, wall)  # backlog older than 15 min: not counted
    assert stats.drain(wall) == []  # 10:00 is not over yet
    drained = stats.drain(base + 66)
    assert drained == [
        {
            "kind": "nginx",
            "ts": base,
            "vhost": "tienda.example.com",
            "requests": 100,
            "status": {"2xx": 95, "3xx": 0, "4xx": 3, "5xx": 2},
            "bytes": 10_000,
            "latency": {"p50": 50.0, "p95": 95.0, "max": 100.0},
        }
    ]
    rest = stats.drain(base + 66, force=True)
    assert len(rest) == 1 and rest[0]["ts"] == base + 60 and rest[0]["status"]["3xx"] == 1 and "latency" not in rest[0]
    assert stats.drain(base + 1000, force=True) == []


def test_nginx_stats_reservoir_keeps_memory_bounded():
    stats = wa.NginxStats("v")
    for i in range(wa.MAX_NGINX_TIMES * 2):
        stats.observe({"status": "200", "request_time": f"{i % 1000 / 1000:.3f}"}, 60.0, 61.0)
    bucket = stats.buckets[60]
    assert len(bucket["times"]) == wa.MAX_NGINX_TIMES and bucket["requests"] == wa.MAX_NGINX_TIMES * 2


# --- configuration -----------------------------------------------------------------------------------------


def base_config(tmp_path, url="http://w", **top):
    return {"url": url, "state_dir": str(tmp_path / "state"), **top}


def test_metrics_config_defaults_and_project_units_from_journald(tmp_path):
    cfg = wa.parse_config(
        base_config(
            tmp_path,
            projects=[
                {
                    "name": "tienda",
                    "project_id": 7,
                    "public_key": KEY,
                    "sources": [{"type": "journald", "units": ["tienda-web.service", "tienda-*"]}],
                },
                {
                    "name": "solo-metricas",
                    "project_id": 8,
                    "public_key": KEY,
                    "metrics": {"units": "blog", "nginx_vhost": "blog.example.com", "paths": ["/var/www/html/blog"]},
                },
            ],
        )
    )
    assert cfg.metrics.enabled and cfg.metrics.interval == 15 and cfg.metrics.host and not cfg.metrics.postgres
    assert cfg.projects[0].metrics.units == ["tienda-web.service", "tienda-*"]
    assert cfg.projects[1].sources == []
    assert cfg.projects[1].metrics.nginx_vhost == "blog.example.com"
    assert cfg.projects[1].metrics_url == "http://w/agent/v1/metrics"


@pytest.mark.parametrize(
    ("metrics", "project_metrics", "error"),
    [
        ({"interval": 1}, None, "interval"),
        ({"host_project": "otro"}, None, "host_project"),
        ({"nada": 1}, None, "clave desconocida"),
        ({"postgres": {"enabled": True, "comando": "psql"}}, None, "clave desconocida"),
        ({}, {"units": ["bad unit;rm"]}, "unidad inválido"),
        ({}, {"paths": ["relativa"]}, "absolutas"),
        ({}, {"databases": ["a b"]}, "base de datos inválido"),
        ({}, {"nginx_vhost": "a b"}, "nginx_vhost"),
        ({"host_name": "con espacio"}, None, "host_name"),
    ],
)
def test_metrics_config_errors(tmp_path, metrics, project_metrics, error):
    project = {"name": "tienda", "project_id": 7, "public_key": KEY, "sources": [{"type": "journald", "units": ["a"]}]}
    if project_metrics is not None:
        project["metrics"] = project_metrics
    with pytest.raises(wa.ConfigError, match=error):
        wa.parse_config(base_config(tmp_path, metrics=metrics, projects=[project]))


def test_project_needs_sources_or_metrics(tmp_path):
    with pytest.raises(wa.ConfigError, match="al menos una fuente"):
        wa.parse_config(base_config(tmp_path, projects=[{"name": "x", "project_id": 1, "public_key": KEY}]))


def test_metrics_disabled_globally(tmp_path):
    cfg = wa.parse_config(
        base_config(
            tmp_path,
            metrics={"enabled": False},
            projects=[
                {"name": "x", "project_id": 1, "public_key": KEY, "sources": [{"type": "journald", "units": "a"}]}
            ],
        )
    )
    assert cfg.projects[0].metrics is None


# --- delivery ----------------------------------------------------------------------------------------------


@pytest.fixture
def warden():
    server = FakeWarden()
    yield server
    server.close()


def metrics_requests(warden):
    return [r for r in warden.accepted() if r["path"] == "/agent/v1/metrics"]


def agent_config(tmp_path, warden, root, systemctl, access_log, **metrics):
    cfg = config(
        tmp_path,
        warden.url,
        [
            {
                "type": "file",
                "name": "nginx-access",
                "paths": [str(access_log)],
                "parser": "nginx_combined",
                "from_beginning": True,
            }
        ],
    )
    cfg.metrics = wa.MetricsConfig(root=str(root), systemctl=systemctl, **metrics)
    cfg.projects[0].metrics = wa.ProjectMetricsConfig(units=["tienda-*"], nginx_vhost="tienda.example.com")
    return cfg


def test_once_sends_host_project_and_nginx_metrics(tmp_path, warden, root, systemctl):
    access = tmp_path / "access.log"
    now = time.time()
    stamp = time.strftime("%d/%b/%Y:%H:%M:%S +0000", time.gmtime(now - 5))
    access.write_text(
        nginx_line(stamp, 200) + "\n" + nginx_line(stamp, 503, rt="1.500") + "\n", encoding="utf-8", newline="\n"
    )
    cfg = agent_config(tmp_path, warden, root, systemctl, access)
    assert run_once(cfg) == 0
    requests = metrics_requests(warden)
    assert requests
    request = requests[0]
    assert request["headers"]["Authorization"] == "Basic " + base64.b64encode(f"7:{KEY}".encode()).decode()
    assert request["headers"]["Content-Encoding"] == "gzip"
    body = request["json"]
    assert body["agent"] == {"name": "warden-agent", "version": wa.__version__}
    assert body["host"]["name"] == "test-host"  # the `host` label
    assert body["host"]["labels"] == {"env": "qa"}
    assert body["host"]["cpuCount"] == 2 and body["host"]["agentVersion"] == wa.__version__
    samples = [s for r in requests for s in r["json"]["samples"]]
    assert [s["kind"] for s in samples] == ["host", "project", "nginx"]  # nginx: the minute is flushed at the end
    host, project, nginx = samples
    assert host["memory"]["usedPercent"] == 75.0 and host["cpu"] is None  # the fixture's counters do not move
    assert [u["name"] for u in project["units"]] == ["tienda-web.service", "tienda-worker.service"]
    assert nginx["vhost"] == "tienda.example.com" and nginx["requests"] == 2
    assert nginx["status"]["5xx"] == 1 and nginx["latency"]["max"] == 1500.0
    assert len(warden.texts()) == 2  # the log lines are shipped as usual


def test_metrics_404_pauses_without_affecting_logs(tmp_path, warden, root, systemctl):
    access = tmp_path / "access.log"
    access.write_text(nginx_line("28/Oct/2026:10:00:00 -0500", 200) + "\n", encoding="utf-8")
    warden.by_path["/agent/v1/metrics"] = [(404, {})] * 5  # an older Warden
    cfg = agent_config(tmp_path, warden, root, systemctl, access)
    agent = wa.Agent(cfg, once=True)
    assert agent.run() == 0
    pipeline = agent.pipelines[0]
    assert pipeline.metrics_stats.snapshot()["rejected"] >= 1
    assert pipeline.metrics_sink.shipper.unsupported_until > time.monotonic()
    dropped = pipeline.metrics_stats.snapshot()["dropped"]
    pipeline.metrics_sink.send([{"kind": "host"}], {})
    assert pipeline.metrics_stats.snapshot()["dropped"] == dropped + 1  # paused: dropped without a request
    assert len(warden.texts()) == 1  # the log line went through


def test_metrics_queue_drops_oldest_without_spool(tmp_path, root):
    cfg = config(tmp_path, "http://127.0.0.1:9", [{"type": "journald", "units": ["a.service"]}])
    cfg.metrics = wa.MetricsConfig(root=str(root), spool=False, queue_max_bytes=1)
    stats = wa.Stats()
    sink = wa.MetricsSink(cfg.projects[0], cfg, stats, once=False)  # shipper not started: nothing is sent
    for i in range(5):
        sink.send([{"kind": "host", "n": i}], {"name": "h"})
    assert len(sink.shipper.queue) == 1 and stats.snapshot()["dropped"] == 4
    assert not sink.shipper.is_full()  # metrics never pause the log readers


def test_check_reports_metrics(tmp_path, warden, root, systemctl):
    access = tmp_path / "access.log"
    access.write_text("", encoding="utf-8")
    cfg = agent_config(tmp_path, warden, root, systemctl, access)
    cfg.projects[0].metrics.units = ["tienda-*", "nope.service"]
    cfg.projects[0].metrics.paths = [str(root / "etc"), str(tmp_path / "no-existe")]
    out = io.StringIO()
    assert wa.check(cfg, out) == 0
    text = out.getvalue()
    assert "Warden acepta métricas en" in text
    assert "servidor 'test-host' (vía tienda): 2 CPU" in text
    assert "tienda-web.service active" in text and "nope.service no existe" in text
    assert f"la carpeta {tmp_path / 'no-existe'} no existe" in text
    assert "peticiones por minuto de tienda.example.com" in text
    assert text.rstrip().endswith("Todo listo.")


def test_check_metrics_404_is_a_warning(tmp_path, warden, root, systemctl):
    access = tmp_path / "access.log"
    access.write_text("", encoding="utf-8")
    cfg = agent_config(tmp_path, warden, root, systemctl, access)
    warden.by_path["/agent/v1/metrics"] = [(404, {})]
    out = io.StringIO()
    assert wa.check(cfg, out) == 0
    assert "Warden no recibe métricas (404)" in out.getvalue()
