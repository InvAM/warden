"""Heatmaps: points extracted from rrweb segments and the page / heatmap API."""

import time

from django.utils import timezone

from replays import heatmap
from replays.models import Replay, ReplayInteraction

# Anchor rrweb timestamps to "now": the heatmap API only reads the last N days, so a fixed epoch would age out.
T0 = int(time.time() * 1000)


def meta(href, w=1280, h=800, at=0):
    return {"type": 4, "timestamp": T0 + at, "data": {"href": href, "width": w, "height": h}}


def click(x, y, at):
    return {"type": 3, "timestamp": T0 + at, "data": {"source": 2, "type": 2, "id": 40, "x": x, "y": y}}


def scroll(y, at, node=1):
    return {"type": 3, "timestamp": T0 + at, "data": {"source": 3, "id": node, "x": 0, "y": y}}


def test_page_path_folds_ids_and_drops_query():
    assert heatmap.page_path("https://tienda.pe/pedidos/8123/?tab=pago#x") == "/pedidos/:id"
    assert heatmap.page_path("https://tienda.pe/") == "/"
    assert heatmap.page_path("https://tienda.pe/u/3f2b8c1e-aaaa-bbbb-cccc-1234567890ab/perfil") == "/u/:id/perfil"
    assert heatmap.page_path(None) == "" and heatmap.page_path("https://[ip]/checkout") == ""


def test_extract_clicks_add_scroll_and_follow_navigation():
    events = [
        meta("https://tienda.pe/checkout"),
        {"type": 2, "timestamp": T0 + 1, "data": {"node": {"id": 1}, "initialOffset": {"top": 0, "left": 0}}},
        click(640, 300, 100),
        scroll(900, 200),
        scroll(50, 210, node=77),  # an inner scrollable element: not the page
        click(100, 120, 300),
        {"type": 3, "timestamp": T0 + 320, "data": {"source": 2, "type": 1, "id": 4, "x": 5, "y": 5}},  # mouse down
        {
            "type": 5,
            "timestamp": T0 + 400,
            "data": {"tag": "breadcrumb", "payload": {"category": "navigation", "data": {"to": "/pedidos/55"}}},
        },
        click(10, 20, 500),
    ]
    points, state = heatmap.extract_interactions(events, None)
    clicks = [(p["path"], p["x"], p["y"]) for p in points if p["kind"] == "click"]
    assert clicks == [("/checkout", 640, 300), ("/checkout", 100, 1020), ("/pedidos/:id", 10, 20)]
    depths = {p["path"]: p["y"] for p in points if p["kind"] == "scroll"}
    assert depths == {"/checkout": 1700, "/pedidos/:id": 800}
    assert state["href"] == "/pedidos/55" and state["sy"] == 0

    # The next segment has no Meta event: the state carries the page and the viewport.
    more, _ = heatmap.extract_interactions([scroll(400, 600), click(7, 8, 700)], state)
    assert [(p["path"], p["y"]) for p in more if p["kind"] == "click"] == [("/pedidos/:id", 408)]


def _replay(project, replay_id="a" * 32):
    now = timezone.now()
    return Replay.objects.create(project=project, replay_id=replay_id, started_at=now, finished_at=now)


def test_store_and_api(api, owner, outsider, project):
    desktop = _replay(project)
    now = timezone.now()
    heatmap.store_interactions(
        desktop, [meta("https://tienda.pe/checkout"), click(640, 300, 10), click(320, 100, 20), scroll(1200, 30)], now
    )
    heatmap.store_interactions(desktop, [scroll(400, 40), click(64, 10, 50)], now)  # same replay, shallower scroll
    desktop.save()
    phone = _replay(project, "b" * 32)
    heatmap.store_interactions(phone, [meta("https://tienda.pe/checkout", 390, 844), click(195, 400, 10)], now)
    phone.save()

    assert ReplayInteraction.objects.filter(kind="scroll", replay=desktop).get().y == 2000  # deepest kept
    base = f"/api/orgs/pattern/projects/{project.slug}/replays/heatmap"
    pages = api(owner).get(f"{base}/pages").json()
    assert pages["pages"] == [
        {"path": "/checkout", "clicks": 3, "sessions": 1, "rage": 0, "lastSeen": pages["pages"][0]["lastSeen"]}
    ]
    assert api(owner).get(f"{base}/pages", {"device": "all"}).json()["pages"][0]["clicks"] == 4

    body = api(owner).get(base, {"path": "/checkout"}).json()
    assert body["clicks"] == 3 and body["sessions"] == 1 and body["viewport"] == {"width": 1280, "height": 800}
    assert sorted(body["points"]) == [[0.05, 410], [0.25, 100], [0.5, 300]]
    assert body["scroll"][0] == {"y": 0, "pct": 100.0} and body["scrollSessions"] == 1
    assert body["sample"]["replayId"] == "a" * 32
    mobile = api(owner).get(base, {"path": "/checkout", "device": "mobile"}).json()
    assert mobile["points"] == [[0.5, 400]] and mobile["viewport"]["width"] == 390

    assert api(owner).get(base).status_code == 400
    assert api(owner).get(base, {"path": "/checkout", "device": "tv"}).status_code == 400
    assert api(outsider).get(f"{base}/pages").status_code in (403, 404)

    # Points go away with their replay.
    desktop.delete()
    assert not ReplayInteraction.objects.filter(replay_id=desktop.pk).exists()


def crumb(selector, at):
    payload = {"timestamp": (T0 + at) / 1000, "category": "ui.click", "message": selector}
    return {"type": 5, "timestamp": T0 + at, "data": {"tag": "breadcrumb", "payload": payload}}


def move(at, *positions):
    data = {"source": 1, "positions": [{"x": x, "y": y, "id": 1, "timeOffset": off} for x, y, off in positions]}
    return {"type": 3, "timestamp": T0 + at, "data": data}


def test_moves_rage_clicks_and_clicked_elements(api, owner, project):
    events = [
        meta("https://tienda.pe/checkout"),
        move(1000, (100, 100, -600), (110, 104, -550), (300, 200, -300), (500, 400, 0)),  # the 2nd is too close in time
        click(640, 300, 2000),
        crumb("button#pagar", 2010),
        click(642, 301, 2200),
        crumb("button#pagar", 2205),
        click(639, 299, 2400),
        crumb("button#pagar", 2410),
        click(100, 50, 9000),
        crumb("a.logo", 9001),
        click(700, 700, 20000),  # no breadcrumb near: no element name
    ]
    points, _ = heatmap.extract_interactions(events, None)
    assert [(p["x"], p["y"]) for p in points if p["kind"] == "move"] == [(100, 100), (300, 200), (500, 400)]
    assert [(p["x"], p["y"]) for p in points if p["kind"] == "rage"] == [(640, 300)]
    assert [p["target"] for p in points if p["kind"] == "click"] == ["button#pagar"] * 3 + ["a.logo", ""]

    replay = _replay(project)
    heatmap.store_interactions(replay, events, timezone.now())
    replay.save()
    base = f"/api/orgs/pattern/projects/{project.slug}/replays/heatmap"
    assert api(owner).get(f"{base}/pages").json()["pages"][0]["rage"] == 1
    body = api(owner).get(base, {"path": "/checkout"}).json()
    assert body["clicks"] == 5 and len(body["moves"]) == 3 and body["rage"] == [[0.5, 300]]
    assert body["elements"][0] == {"target": "button#pagar", "clicks": 3, "sessions": 1, "pct": 60.0}
    assert [e["target"] for e in body["elements"]] == ["button#pagar", "a.logo"]
    recording = body["recordings"][0]
    assert recording["replayId"] == "a" * 32 and recording["clicks"] == 5 and recording["rage"] == 1
    assert recording["scrollDepth"] == 800
