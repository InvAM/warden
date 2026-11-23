# Servers: server performance metrics from warden-agent (whole host and per project)

Backend app `backend/servers/`, frontend module `frontend/src/features/servers/`:

- org routes `/:org/servers` (list), `/:org/servers/:hostId` (detail) and `/:org/servers/alerts` (rules, incidents,
  retention), with the sidebar entry "Servidores";
- the project route `/:org/:project/server` (project tab "Servidor").

The agent's config generator ("Logs → Enviar logs y uso → Agente de servidor: logs y métricas", in the logs feature) also
writes the metrics settings.

The data comes from **warden-agent ≥ 1.1** (`agent/warden_agent.py`, see `agent/README.md`). It already ships logs. Every
`[metrics] interval` seconds (15 by default) it also measures:

- **the server**, from `/proc` and statvfs:
  - CPU % (user, system, iowait, steal);
  - load 1/5/15;
  - memory and swap;
  - each real mount (usage %, free space, inodes);
  - bytes/s and busy % of each whole disk;
  - bytes/s, errors and drops of each network interface;
  - processes, open files and uptime.
- **each project's resources**, from its `[projects.metrics]`:
  - the systemd units, from their cgroup (`/sys/fs/cgroup/system.slice/<unit>/`): CPU as a % of the whole server, memory
    (current and peak), disk bytes/s and process count;
  - the state of those units, from `systemctl show`: ActiveState, SubState, NRestarts and main process start time;
  - nginx requests per minute (2xx/3xx/4xx/5xx, bytes, p50/p95/max latency), computed from the access lines the agent
    already tails (`parser = "nginx_combined"`);
  - the size of folders, measured at most every 10 minutes;
  - optionally PostgreSQL databases (size, connections, commits/rollbacks per second, deadlocks) through `psql`.

The server metrics travel with one project of the agent: `host_project`, by default the first project with metrics.
Each project's resources go with its own key.

## Ingestion: `POST /agent/v1/metrics`

The root route lives in `servers/push_urls.py`, included before the agent files and the SPA. Authentication is exactly
the log push's (`logs.push.authenticate_push`):

- `Authorization: Basic base64(<project id>:<public key>)`;
- Bearer / `X-Warden-Key` / `X-Sentry-Auth` with the public key.

The body is gzip (or plain) JSON:

```json
{
  "agent": {"name": "warden-agent", "version": "1.1.0"},
  "host": {
    "name": "qa-ec2", "hostname": "ip-192-168-2-133", "os": "Debian GNU/Linux 13 (trixie)",
    "kernel": "6.12.48+deb13-cloud-amd64", "cpuCount": 2, "memTotal": 4096000000, "bootTime": 1761000000,
    "labels": {"env": "qa"}, "agentVersion": "1.1.0"
  },
  "samples": [
    {"kind": "host", "ts": 1761664979.5,
     "cpu": {"percent": 12.5, "user": 9.0, "system": 3.0, "iowait": 0.5, "steal": 0.0},
     "cpuCount": 2, "load": [0.4, 0.3, 0.2],
     "memory": {"total": 4096000000, "available": 2048000000, "used": 2048000000, "usedPercent": 50.0,
                "swapTotal": 0, "swapUsed": 0, "swapUsedPercent": 0.0},
     "mounts": [{"mount": "/", "fstype": "ext4", "total": 32e9, "used": 12e9, "free": 20e9,
                 "usedPercent": 37.5, "inodesUsedPercent": 4.1}],
     "disks": [{"device": "nvme0n1", "readBps": 1024.0, "writeBps": 40960.0, "util": 1.2}],
     "net": [{"iface": "ens5", "rxBps": 5000.0, "txBps": 9000.0, "errors": 0, "drops": 0}],
     "uptime": 864000, "processes": {"total": 180, "running": 2, "blocked": 0},
     "fds": {"used": 1500, "max": 9223372036854775807, "usedPercent": 0.0}},
    {"kind": "project", "ts": 1761664979.5,
     "units": [{"name": "warden-web.service", "load": "loaded", "active": "active", "sub": "running",
                "restarts": 0, "startedAt": 1761600000, "cpu": 2.5, "cpuCores": 0.05, "memory": 157286400,
                "memoryPeak": 209715200, "ioReadBps": 0.0, "ioWriteBps": 512.0, "pids": 5}],
     "paths": [{"path": "/var/www/html/warden", "bytes": 734003200, "files": 41234, "partial": false, "at": 1761664900}],
     "databases": [{"name": "warden", "size": 52428800, "connections": 4, "commitsPerSec": 3.2,
                    "rollbacksPerSec": 0.0, "deadlocks": 0}]},
    {"kind": "nginx", "ts": 1761664920, "vhost": "warden.patternqa.com", "requests": 120,
     "status": {"2xx": 110, "3xx": 4, "4xx": 5, "5xx": 1}, "bytes": 2048000,
     "latency": {"p50": 35.0, "p95": 240.0, "max": 1200.0}}
  ]
}
```

Responses:

- `204` on success. An empty `samples` without `host` is what `warden_agent.py --check` sends to test the key.
- `X-Warden-Skipped-Points: <n>` when the host's series limit was reached.
- `400` for invalid JSON, a bad `host.name`, `samples` that is not a list, or too many samples.
- `401` for a bad key.
- `413` for a body over `WARDEN_SERVER_MAX_BODY`.
- `429` with `Retry-After` over `WARDEN_SERVER_RATE_LIMIT` requests per minute and project. The agent retries.

`ingestion.store()`:

1. Validates the host block and the samples. Unknown fields are ignored and bad values skipped. Samples older than
   `max_retention_days` are dropped; future ones are clamped to the reception time.
2. Runs the privacy scrubbers on every stored name: host facts and labels, mounts, devices, interfaces, units, folders,
   databases and vhosts (`run_payload_scrubbers(ctx, "server_metrics", {"names": [...]})`). A failure drops the whole
   request (fail closed) and answers `204` with `X-Warden-Dropped: scrub`, so the agent does not retry.
3. Upserts the host (organization + `host.name`) and the host ↔ project link (`HostProject`), with their latest values.
4. Creates the series, up to `WARDEN_SERVER_MAX_SERIES_PER_HOST`.
5. Merges each value into its minute with one multi-row `INSERT … ON CONFLICT (series_id, ts) DO UPDATE` (`n`, `sum`,
   `min`, `max`, `last`). A minute sent twice adds up; the agent sends the current nginx minute when it stops.
6. Compares units with the previous sample. A higher `NRestarts`, or a main process start time that moved, queues a
   restart notice.
7. Points older than 2 hours mark their hour in `DirtyHour`, so the rollup recomputes it (a spool replay after an
   outage).

## Models (`servers/models.py`)

| Model | |
| --- | --- |
| `Host` | org + `name` (unique), hostname, OS, kernel, agent version, CPU count, total memory, boot time, labels, first/last seen, `current` (latest host sample) |
| `HostProject` | host ↔ project, last seen, `current` (latest units, folders, databases and last minute per vhost) |
| `Series` | host, project (null = host-level), `metric`, `target` (mount, device, interface, unit, vhost, folder, database); partial unique constraints for host-level and project series |
| `MinutePoint` / `HourPoint` | series, `ts`, `n`, `sum`, `min`, `max`, `last` (unique series + ts) |
| `DirtyHour` | hours to roll up again |
| `ServerSettings` | per-org retention overrides |
| `MetricRateWindow` | per-project requests in the current minute |
| `ServerAlertRule` / `ServerIncident` / `ServerNotification` | alerts (below) |

The metric catalog lives in `servers/catalog.py` (key, Spanish label, unit, `gauge` or `sum`). A gauge's value is
`sum / n`; a `sum` metric (requests, 5xx, bytes, network errors, deadlocks) is a count per minute.

| Scope | Metrics |
| --- | --- |
| Host | `cpu.percent`, `cpu.user`, `cpu.system`, `cpu.iowait`, `cpu.steal`, `load.1`, `load.5`, `load.15`, `mem.used_percent`, `mem.used`, `mem.available`, `swap.used`, `swap.used_percent` |
| Host, per mount | `disk.used_percent`, `disk.used`, `disk.free`, `disk.inodes_percent` |
| Host, per device / interface | `diskio.read`, `diskio.write`, `diskio.util`; `net.rx`, `net.tx`, `net.errors` |
| Host, processes | `procs.total`, `procs.running`, `procs.blocked`, `fds.used` |
| Project, per unit | `unit.cpu` (% of the server), `unit.memory`, `unit.io_read`, `unit.io_write`, `unit.pids`, `unit.up` (1/0), `unit.restarts` |
| Project, totals of its units | `project.cpu`, `project.memory` |
| Project, per vhost | `http.requests`, `http.2xx`, `http.3xx`, `http.4xx`, `http.5xx`, `http.bytes`, `http.p50`, `http.p95`, `http.max` (ms) |
| Project, per folder | `path.bytes`, `path.files` |
| Project, per database | `db.size`, `db.connections`, `db.commits`, `db.rollbacks` (per second), `db.deadlocks` |

## Periodic jobs and retention

| Job | Every | |
| --- | --- | --- |
| `servers.alerts` | 60 s | evaluate rules → incidents → notifications |
| `servers.notifications` | 5 s | deliver the outbox (5 attempts, exponential backoff) |
| `servers.rollup` | 5 min | recompute the hourly points of the last 3 hours and of the dirty hours; idempotent |
| `servers.retention` | 1 h | see below |

`servers.retention` deletes, per organization:

- minute points older than `WARDEN_SERVER_MINUTE_RETENTION_DAYS` (default **7**);
- hourly points older than `WARDEN_SERVER_HOUR_RETENTION_DAYS` (default **90**);
- series, project links and hosts not seen for the hourly retention;
- resolved incidents after 90 days and sent notifications after 30 days.

Organizations override both retentions in `ServerSettings` ("Cuánto tiempo guardar" on the alerts page, admins), capped
by `WARDEN_SERVER_MAX_RETENTION_DAYS` (400). Project-level points are registered with
`warden.retention.register_project_data` (`servers.minutes`, `servers.hours`, `project_field="series__project"`), so a
project's privacy retention and purge-by-date cover them.

Other settings (env or Django settings):

| Setting | Default |
| --- | --- |
| `WARDEN_SERVER_RATE_LIMIT` | 120 requests/min per project |
| `WARDEN_SERVER_MAX_BODY` | 4 MB |
| `WARDEN_SERVER_MAX_SAMPLES` | 500 per request |
| `WARDEN_SERVER_MAX_SERIES_PER_HOST` | 3000 |
| `WARDEN_SERVER_MAX_HOSTS` | 200 per organization |

## Alerts (`servers/alerting.py`)

There is one rule per kind and organization, created with its defaults the first time it is needed. Rules are edited on
`/:org/servers/alerts` (admins).

| Kind | Default | Fires |
| --- | --- | --- |
| `cpu` | critical > 90 %, warning > 75 %, 5 min | every minute average of the window above the threshold (sustained) |
| `memory` | critical > 90 %, warning > 80 %, 5 min | same, with `mem.used_percent` |
| `disk` | critical > 85 %, warning > 75 % | the latest usage of a mount |
| `unit_down` | — | a unit of a project that sent data in the last 5 min is not `active` / `reloading` / `activating` |
| `unit_restart` | at most one notice every 15 min per unit | detected at ingestion (no incident) |
| `silent` | > 5 min without data | host `last_seen` |
| `http_5xx` | critical > 5 %, warning > 2 %, 5 min window, ≥ 20 requests | 5xx / requests of a vhost |

How incidents work:

- An incident is (rule, host, project or null, target: unit, mount or vhost).
- It opens when its condition is true, escalates from warning to critical, and resolves when the condition is false.
- Opening, escalation and resolution each queue a `ServerNotification`.
- A disabled rule resolves its incidents without a notice.
- Hosts without data for more than 5 minutes (or the silent threshold) are only judged by `silent`.

Actions use the alert rules' schema (`alerts.schema.normalize_actions`), plus `{"type": "email", "target": "admins"}`,
which is the default. The `admins` target means the org's admins and owners. The page edits email (admins, all members,
addresses), Slack and a generic webhook for all rules at once; the API accepts per-rule actions, Teams and Discord.

Delivery reuses `alerts.senders` (`send_email`, `slack_payload`, `teams_payload`, `discord_payload`, `webhook_payload`,
`post_json`). Webhook URLs are masked for members.

## Web API (session auth; members read, admins write)

| Method and path | |
| --- | --- |
| `GET /api/orgs/{org}/servers` | `{"hosts": [...], "silentMinutes", "canManage"}` |
| `GET /api/orgs/{org}/servers/{id}` | `{"host": {... , "current": {cpu, memory, mounts, disks, net, load, processes, fds, uptime}}, "projects": [...], "incidents": [...], "canManage"}` |
| `DELETE /api/orgs/{org}/servers/{id}` | admin; forgets the host and its data (it comes back if its agent keeps sending) |
| `GET /api/orgs/{org}/servers/{id}/series?metrics=a,b&period=1h\|6h\|24h\|7d\|30d[&project=slug][&target=]` | `{"period", "step", "start", "end", "series": [...]}` |
| `GET\|PUT /api/orgs/{org}/servers/alerts` | `{"rules": [{kind, label, description, enabled, threshold, warningThreshold, minutes, minRequests, actions, updatedAt}], "canManage"}`; PUT `{"rules": [{kind, ...changes}]}` (admin) |
| `POST /api/orgs/{org}/servers/alerts/test` | `{"actions": [...]}` (optional; default: the rules' actions); admin; `202` |
| `GET /api/orgs/{org}/servers/incidents?status=open\|all[&host=][&limit=]` | `{"results": [{id, kind, title, severity, host, project, target, startedAt, resolvedAt, threshold, lastValue, peakValue}]}` |
| `GET\|PUT /api/orgs/{org}/servers/settings` | `{"minuteRetentionDays", "hourRetentionDays", "defaults", "maxRetentionDays", "canManage"}` (null = default) |
| `GET /api/orgs/{org}/projects/{project}/servers` | `{"hosts": [{"host", "project", "units", "paths", "databases", "vhosts", "usage", ...}], "incidents"}` |
| `GET /api/orgs/{org}/projects/{project}/servers/series?host={id}&metrics=&period=` | the project's series on that host |

Field details:

- The list's host fields: `id`, `name`, `hostname`, `os`, `kernel`, `agentVersion`, `cpuCount`, `memTotal`, `bootTime`,
  `labels`, `firstSeen`, `lastSeen`, `currentAt`, `status`, `cpu`, `memory`, `disk`, `load`, `uptime`, `sparkline`,
  `projects`, `incidents`.
- `status` is `ok`, `warning`, `critical` or `silent`. `sparkline` holds 60 CPU minute averages (`null` where missing).
- `disk` is the fullest mount.
- Each detail project carries `project`, `units`, `paths`, `databases`, `vhosts` and `usage`.
- `usage` covers the last hour: `cpu` (latest), `cpuAvg`, `memory`, `requestsPerMin`, `errors5xx`, `p95` and
  `diskBytes`.
- Each series has `metric`, `label`, `unit`, `agg`, `perMinute`, `target`, `project` and
  `points: [[epoch_s, value, max]]`.
- Series buckets: 1 h → 1 min, 6 h → 5 min, 24 h → 10 min (minute points); 7 d → 1 h, 30 d → 6 h (hourly points).
- A gauge's value is the average and `max` is the peak. `sum` metrics are shown per minute (`perMinute: true`).

Visibility:

- Host-level data (CPU, memory, disks, network) is visible to every member of the organization.
- Project data (units, vhosts, folders, databases, project series and incidents) follows project visibility
  (`warden.api.visible_projects`, teams).
- Non-members get 404.

## Tests

- `tests/test_agent_metrics.py`: the agent's collectors on a fixture `/proc` + cgroup v2/v1 tree, `systemctl` / `psql`
  parsing with fake binaries, nginx per-minute counters and percentiles, folder sizes, config validation, delivery,
  the 404 pause, drop-oldest and `--check`.
- `tests/test_servers_ingest.py`: auth, validation, rate limit, storage and merging, scrubbing, rollups, retention and
  the retention registry.
- `tests/test_servers_api.py`: API, visibility, series buckets, rules, test notification, settings, incident
  evaluation and the channels.
- `tests/test_agent_e2e.py::test_agent_once_ships_metrics_to_warden`: the real agent process (`--check`, `--once`)
  against `live_server`, from the fixture tree into the servers tables and API.

The servers and e2e tests also pass on PostgreSQL 18 (`DATABASE_URL`).

## Limitations

- Linux only, and the agent is not verified on a real server by these tests. Collectors read `/proc`, `/sys` and
  cgroups (v2, with a basic v1 fallback: no per-unit disk I/O). The fixture tree mirrors the kernel formats.
- Per-unit CPU and memory need systemd units with their own cgroup (`system.slice/<unit>`). Processes started outside
  systemd only count in the server totals. Unit patterns (`tienda-*`) match running units only.
- nginx request metrics come from the access log the agent tails for that project. With a vhost logging into the
  shared `access.log`, every site's requests are counted. Latency needs `$request_time` in the `log_format` (see
  `agent/README.md`). Minutes come from nginx's `$time_local`; backlog lines older than 15 minutes are not counted.
- A minute merges up to 4 samples (every 15 s). Short spikes under 15 s are not seen.
- p95 of an hour is the average of the minute p95s, and of a 6 h / 30 d bucket the average of the hourly ones: an
  approximation.
- Folder sizes are bounded (`du_max_entries` 200 000, `du_max_seconds` 5 s): a larger folder shows `partial`.
- No anomaly detection: thresholds only. Rules apply to every host of the organization; there is no per-host threshold.
