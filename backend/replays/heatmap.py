"""Heatmaps over session replays: where people click and how far they scroll on each page.

At ingestion every recording segment is scanned for rrweb interaction events and reduced to points
(`ReplayInteraction`): only coordinates, viewport size and the page path — never text or values.

- click: `IncrementalSnapshot` (type 3) with `source` 2 (mouse interaction) and `type` 2 (click). rrweb gives viewport
  coordinates; the page scroll position at that moment is added, so `y` is a position in the whole page.
- scroll: the deepest point reached per replay and page (`scroll y + viewport height`), one row each.
- move: where the pointer (or the finger) passes, sampled (`source` 1 mouse move, 6 touch move): attention.
- rage: three or more clicks on the same spot within a second: a sign of frustration ("rage click").

A click also keeps the selector of the element (`target`), taken from the SDK's `ui.click` breadcrumb that
travels in the same recording, so the page can rank its most clicked elements.

The page is the path of the URL with ids folded (`/pedidos/8123` → `/pedidos/:id`) so visits to the same screen add
up; query strings and fragments are dropped. The URL comes from rrweb `Meta` events and, for single-page apps, from
the SDK's navigation breadcrumbs. What carries over between segments (URL, viewport, scroll) is kept in
`Replay.heat_state`. Points are deleted with their replay (retention, purge).
"""

import re
import statistics
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from django.db.models import Count, Max
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from warden.api import bad_request, get_project, int_param, iso

from .models import Replay, ReplayInteraction

FULL_SNAPSHOT, INCREMENTAL, META, CUSTOM = 2, 3, 4, 5
SOURCE_MOUSE_MOVE, SOURCE_MOUSE_INTERACTION, SOURCE_SCROLL, SOURCE_VIEWPORT, SOURCE_TOUCH_MOVE = 1, 2, 3, 4, 6
MOUSE_CLICK = 2
MAX_POINTS_PER_SEGMENT = 500
MAX_MOVES_PER_SEGMENT = 400
MOVE_SAMPLE_MS = 200  # one pointer position kept per interval
RAGE_CLICKS, RAGE_WINDOW_MS, RAGE_RADIUS = 3, 1000, 30
TARGET_WINDOW_MS = 600  # a click and its `ui.click` breadcrumb are this close at most
POINT_KINDS = ("click", "move", "rage")
MAX_POINTS_RESPONSE = 8000
MAX_PAGE = 60_000  # px; guards against absurd coordinates
DEVICES = {"mobile": (0, 767), "tablet": (768, 1099), "desktop": (1100, 100_000)}
SCROLL_STEP = 200

_ID_SEGMENT = re.compile(r"^(\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]{20,}|[0-9a-f]{16,})$", re.I)


def page_path(url) -> str:
    if not isinstance(url, str) or not url:
        return ""
    try:
        path = urlsplit(url).path or "/"
    except ValueError:  # e.g. a host the privacy scrubber replaced with "[ip]"
        return ""
    parts = [":id" if _ID_SEGMENT.match(p) else p for p in path.split("/")]
    path = "/".join(parts)
    if len(path) > 1:
        path = path.rstrip("/")
    return path[:300] or "/"


def _int(value, low=0, high=MAX_PAGE) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = int(value)
    return value if low <= value <= high else None


def extract_interactions(events: list, state: dict | None) -> tuple[list[dict], dict]:
    """(points, new state). `state` = {href, w, h, sy, doc}; points = {kind, path, x, y, vw, vh, ts, target}."""
    state = dict(state or {})
    points: list[dict] = []
    depth: dict[str, int] = {}
    moves = 0
    last_move = 0.0
    targets: list[tuple[float, str]] = []  # (ms, selector) of the SDK's click breadcrumbs

    def point(kind, x, y, ts):
        return {
            "kind": kind,
            "path": page_path(state.get("href")),
            "x": min(x, state["w"]),
            "y": min(y + int(state.get("sy") or 0), MAX_PAGE),
            "vw": state["w"],
            "vh": state.get("h") or 0,
            "ts": ts,
            "target": "",
        }

    def see_depth():
        path = page_path(state.get("href"))
        if path and state.get("h"):
            depth[path] = max(depth.get(path, 0), int(state.get("sy") or 0) + int(state["h"]))

    for event in sorted((e for e in events if isinstance(e, dict)), key=lambda e: e.get("timestamp") or 0):
        kind, data = event.get("type"), event.get("data")
        if not isinstance(data, dict):
            continue
        if kind == META:
            state.update(href=data.get("href"), sy=0)
            if _int(data.get("width")) and _int(data.get("height")):
                state.update(w=_int(data["width"]), h=_int(data["height"]))
            see_depth()
        elif kind == FULL_SNAPSHOT:
            node = data.get("node")
            if isinstance(node, dict) and isinstance(node.get("id"), int):
                state["doc"] = node["id"]
            offset = data.get("initialOffset")
            if isinstance(offset, dict) and _int(offset.get("top")) is not None:
                state["sy"] = _int(offset["top"])
            see_depth()
        elif kind == CUSTOM:
            payload = data.get("payload")
            if not isinstance(payload, dict):
                continue
            to = None
            if data.get("tag") == "breadcrumb" and payload.get("category") in ("ui.click", "ui.tap"):
                message, at = payload.get("message"), payload.get("timestamp")
                if isinstance(message, str) and message and isinstance(at, int | float):
                    targets.append((at * 1000 if at < 1e11 else at, message[:200]))
            if data.get("tag") == "breadcrumb" and payload.get("category") == "navigation":
                to = (payload.get("data") or {}).get("to") if isinstance(payload.get("data"), dict) else None
            elif data.get("tag") == "performanceSpan" and str(payload.get("op") or "").startswith("navigation."):
                to = payload.get("description")
            if isinstance(to, str) and to and page_path(to) != page_path(state.get("href")):
                state.update(href=to, sy=0)
                see_depth()
        elif kind == INCREMENTAL:
            source = data.get("source")
            if source == SOURCE_VIEWPORT and _int(data.get("width")) and _int(data.get("height")):
                state.update(w=_int(data["width"]), h=_int(data["height"]))
            elif source == SOURCE_SCROLL and data.get("id") == state.get("doc", 1):
                y = _int(data.get("y"))
                if y is not None:
                    state["sy"] = y
                    see_depth()
            elif source == SOURCE_MOUSE_INTERACTION and data.get("type") == MOUSE_CLICK:
                x, y = _int(data.get("x")), _int(data.get("y"))
                path = page_path(state.get("href"))
                if x is None or y is None or not path or not state.get("w") or len(points) >= MAX_POINTS_PER_SEGMENT:
                    continue
                points.append(point("click", x, y, event.get("timestamp")))
            elif source in (SOURCE_MOUSE_MOVE, SOURCE_TOUCH_MOVE) and isinstance(data.get("positions"), list):
                if not page_path(state.get("href")) or not state.get("w"):
                    continue
                base = event.get("timestamp") if isinstance(event.get("timestamp"), int | float) else 0
                for pos in data["positions"]:
                    if not isinstance(pos, dict) or moves >= MAX_MOVES_PER_SEGMENT:
                        continue
                    x, y = _int(pos.get("x")), _int(pos.get("y"))
                    offset = pos.get("timeOffset") if isinstance(pos.get("timeOffset"), int | float) else 0
                    at = base + offset
                    if x is None or y is None or abs(at - last_move) < MOVE_SAMPLE_MS:
                        continue
                    last_move = at
                    moves += 1
                    points.append(point("move", x, y, at))
    clicks = sorted((p for p in points if p["kind"] == "click"), key=lambda p: p["ts"] or 0)
    for p in clicks:
        near = [(abs(at - (p["ts"] or 0)), sel) for at, sel in targets if abs(at - (p["ts"] or 0)) <= TARGET_WINDOW_MS]
        if near:
            p["target"] = min(near)[1]
    i = 0
    while i < len(clicks):
        first = clicks[i]
        j = i + 1
        while (
            j < len(clicks)
            and clicks[j]["path"] == first["path"]
            and (clicks[j]["ts"] or 0) - (first["ts"] or 0) <= RAGE_WINDOW_MS
            and abs(clicks[j]["x"] - first["x"]) <= RAGE_RADIUS
            and abs(clicks[j]["y"] - first["y"]) <= RAGE_RADIUS
        ):
            j += 1
        if j - i >= RAGE_CLICKS:
            points.append({**first, "kind": "rage"})
            i = j
        else:
            i += 1
    for path, value in depth.items():
        points.append(
            {
                "kind": "scroll",
                "path": path,
                "x": 0,
                "y": min(value, MAX_PAGE),
                "vw": state.get("w") or 0,
                "vh": state.get("h") or 0,
                "ts": None,
                "target": "",
            }
        )
    return points, state


def _when(ts, fallback: datetime) -> datetime:
    if isinstance(ts, int | float) and not isinstance(ts, bool) and ts > 0:
        try:
            return datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts, UTC)
        except (OverflowError, OSError, ValueError):
            pass
    return fallback


def store_interactions(replay: Replay, events: list, fallback: datetime) -> int:
    """Called inside the segment transaction (the replay row is locked). Updates `replay.heat_state` in memory."""
    points, replay.heat_state = extract_interactions(events, replay.heat_state)
    clicks = [p for p in points if p["kind"] == "click"]
    ReplayInteraction.objects.bulk_create(
        [
            ReplayInteraction(
                project_id=replay.project_id,
                replay=replay,
                kind=p["kind"],
                path=p["path"],
                x=p["x"],
                y=p["y"],
                vw=p["vw"],
                vh=p["vh"],
                target=p["target"],
                timestamp=_when(p["ts"], fallback),
            )
            for p in points
            if p["kind"] in POINT_KINDS
        ]
    )
    for p in points:
        if p["kind"] != "scroll" or not p["vw"]:
            continue
        row = ReplayInteraction.objects.filter(replay=replay, kind="scroll", path=p["path"]).first()
        if row is None:
            ReplayInteraction.objects.create(
                project_id=replay.project_id,
                replay=replay,
                kind="scroll",
                path=p["path"],
                x=0,
                y=p["y"],
                vw=p["vw"],
                vh=p["vh"],
                timestamp=fallback,
            )
        elif p["y"] > row.y:
            row.y = p["y"]
            row.save(update_fields=["y"])
    return len(clicks)


def rebuild(replay: Replay) -> int:
    """Recompute the points of a stored replay from its segments (backfill)."""
    import json
    import zlib

    ReplayInteraction.objects.filter(replay=replay).delete()
    replay.heat_state = {}
    total = 0
    for segment in replay.segments.order_by("segment_id"):
        try:
            events = json.loads(zlib.decompress(bytes(segment.data)))
        except (zlib.error, ValueError):
            continue
        total += store_interactions(replay, events if isinstance(events, list) else [], segment.timestamp)
    replay.save(update_fields=["heat_state"])
    return total


# ---------------------------------------------------------------- API


def _scope(request, project):
    days = int_param(request, "days", 7, 1, 90)
    device = request.query_params.get("device") or "desktop"
    if device not in DEVICES and device != "all":
        raise bad_request("Dispositivo inválido (usa desktop, tablet, mobile o all).")
    rows = ReplayInteraction.objects.filter(project=project, timestamp__gte=timezone.now() - timedelta(days=days))
    if device != "all":
        low, high = DEVICES[device]
        rows = rows.filter(vw__gte=low, vw__lte=high)
    return rows, days, device


def _recordings(rows) -> list[dict]:
    """The sessions behind a heatmap, most frustrated first, then most active: what to watch."""
    stats: dict[int, dict] = {}
    for replay_pk, kind, n, deepest in rows.values_list("replay_id", "kind").annotate(n=Count("id"), deepest=Max("y")):
        s = stats.setdefault(replay_pk, {"click": 0, "rage": 0, "move": 0, "scroll": 0})
        s[kind] = deepest if kind == "scroll" else n
    top = sorted(stats.items(), key=lambda kv: (-kv[1]["rage"], -kv[1]["click"]))[:20]
    replays = Replay.objects.in_bulk([pk for pk, _ in top])
    out = []
    for pk, s in top:
        replay = replays.get(pk)
        if replay is None:
            continue
        out.append(
            {
                "replayId": replay.replay_id,
                "startedAt": iso(replay.started_at),
                "durationMs": int((replay.finished_at - replay.started_at).total_seconds() * 1000),
                "clicks": s["click"],
                "rage": s["rage"],
                "scrollDepth": s["scroll"],
                "errorCount": replay.error_count,
            }
        )
    return out


class HeatmapPagesView(APIView):
    """Pages with recorded interactions, most clicked first."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        rows, days, device = _scope(request, project)
        pages = (
            rows.filter(kind="click")
            .values("path")
            .annotate(clicks=Count("id"), sessions=Count("replay_id", distinct=True), last=Max("timestamp"))
            .order_by("-clicks", "path")[:100]
        )
        rage = dict(rows.filter(kind="rage").values("path").annotate(n=Count("id")).values_list("path", "n"))
        return Response(
            {
                "days": days,
                "device": device,
                "pages": [
                    {
                        "path": p["path"],
                        "clicks": p["clicks"],
                        "sessions": p["sessions"],
                        "rage": rage.get(p["path"], 0),
                        "lastSeen": iso(p["last"]),
                    }
                    for p in pages
                ],
            }
        )


class HeatmapView(APIView):
    """Click points and scroll reach of one page. `x` is a fraction of the viewport width (0..1), `y` page pixels."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        path = request.query_params.get("path") or ""
        if not path:
            raise bad_request("Falta el parámetro `path`.")
        rows, days, device = _scope(request, project)
        rows = rows.filter(path=path)
        clicks = list(
            rows.filter(kind="click")
            .order_by("-timestamp")
            .values_list("x", "y", "vw", "vh", "replay_id", "timestamp")[:MAX_POINTS_RESPONSE]
        )
        total = rows.filter(kind="click").count()
        depths = sorted(rows.filter(kind="scroll").values_list("y", flat=True))
        widths = [c[2] for c in clicks if c[2]] or [1280]
        heights = [c[3] for c in clicks if c[3]] or [800]
        page_height = max([c[1] for c in clicks] + list(depths) + [heights[0]])
        scroll = []
        if depths:
            for y in range(0, page_height + SCROLL_STEP, SCROLL_STEP):
                reached = sum(1 for d in depths if d >= y)
                scroll.append({"y": y, "pct": round(100 * reached / len(depths), 1)})
        sample = None
        if clicks:
            # The background: the most recent replay that clicked here, at the moment of its first click on the page.
            replay_pk = clicks[0][4]
            first = min(c[5] for c in clicks if c[4] == replay_pk)
            replay = Replay.objects.filter(pk=replay_pk).first()
            if replay is not None:
                sample = {"replayId": replay.replay_id, "epochMs": int(first.timestamp() * 1000)}
        extra = {
            kind: list(rows.filter(kind=kind).order_by("-timestamp").values_list("x", "y", "vw")[:MAX_POINTS_RESPONSE])
            for kind in ("move", "rage")
        }
        elements = (
            rows.filter(kind="click")
            .exclude(target="")
            .values("target")
            .annotate(clicks=Count("id"), sessions=Count("replay_id", distinct=True))
            .order_by("-clicks", "target")[:12]
        )
        return Response(
            {
                "path": path,
                "days": days,
                "device": device,
                "moves": [[round(x / vw, 4) if vw else 0, y] for x, y, vw in extra["move"]],
                "rage": [[round(x / vw, 4) if vw else 0, y] for x, y, vw in extra["rage"]],
                "elements": [
                    {
                        "target": e["target"],
                        "clicks": e["clicks"],
                        "sessions": e["sessions"],
                        "pct": round(100 * e["clicks"] / total, 1) if total else 0,
                    }
                    for e in elements
                ],
                "recordings": _recordings(rows),
                "clicks": total,
                "sessions": len({c[4] for c in clicks}),
                "viewport": {"width": int(statistics.median(widths)), "height": int(statistics.median(heights))},
                "pageHeight": page_height,
                "points": [[round(x / vw, 4) if vw else 0, y] for x, y, vw, _, _, _ in clicks],
                "truncated": total > len(clicks),
                "scroll": scroll,
                "scrollSessions": len(depths),
                "sample": sample,
            }
        )
