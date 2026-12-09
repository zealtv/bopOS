"""Real dashboard: the Seats map draws markers at screen size.

The map used to draw everything in metres, so a Seat in a 29 x 64 m room was a
4 px dot. Markers, numerals, rings, hit areas, point handles, the origin mark and
the listener are now drawn in pixels inside a group scaled by metres-per-pixel,
and the viewBox is the map's own box, so the room fills it with 30 px clear
(seats-map-large/2-screen-markers). Three rooms: the 29 x 64 m, 54-Seat room
the report came from, the 10 x 8 m room that used to look right, and a 60 x 60 m
room with 500 Seats. Set BOPOS_SHOTS to a directory to also save captures.
"""
from contextlib import contextmanager
from dashboard_process import launch_dashboard
import itertools
import json
import math
import os
import random
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright
from verify_log_destination import free_port, physical_host, wait_http, stop, write_fixture, ROOT
from project_fixture import data_root

SHOTS = os.environ.get("BOPOS_SHOTS")
LISTENER = {"x": 5, "y": 4, "heading": 90, "range": 3}


def lattice(columns, rows, pitch, left, top, jitter, seed):
    """Seat positions on a jittered lattice; the jitter keeps neighbours 2.4+ m apart."""
    rng = random.Random(seed)
    return [[round(left + c * pitch + rng.uniform(-jitter, jitter), 2),
             round(top + r * pitch + rng.uniform(-jitter, jitter), 2)]
            for r in range(rows) for c in range(columns)]


def neighbour_stats(positions):
    near = sorted(min(math.dist(p, q) for j, q in enumerate(positions) if j != i)
                  for i, p in enumerate(positions))
    return near[0], near[len(near) // 4], near[len(near) // 2], near[-1]


def room_fixture(width, depth, positions, unplaced=0, named=()):
    """A fixture writer: Seats at `positions`, then `unplaced` Seats without any."""
    def write(root):
        patches, assets, state, manifest = write_fixture(root)
        data = json.loads(Path(state).read_text(encoding="utf-8"))
        data["room"] = {"width": width, "depth": depth, "origin": [0, 0]}
        data["device_registry"] = {}
        seats = {}
        for index, position in enumerate(positions):
            name = named[index] if index < len(named) and named[index] else f"Seat {index}"
            seats[str(index)] = {"id": index, "name": name, "bound": None,
                                 "positions": [position], "params": {}}
        for extra in range(unplaced):
            index = len(positions) + extra
            seats[str(index)] = {"id": index, "name": f"Seat {index}", "bound": None,
                                 "positions": [], "params": {}}
        data["seats"] = seats
        Path(state).write_text(json.dumps(data), encoding="utf-8")
        return patches, assets, state
    return write


@contextmanager
def dashboard_page(write, viewport, errors):
    with tempfile.TemporaryDirectory(prefix="bopos-markers-") as root:
        patches, assets, state = write(root)
        host = physical_host()
        http_port = free_port(socket.SOCK_STREAM)
        base = f"http://127.0.0.1:{http_port}"
        with (Path(root) / "dashboard.log").open("w") as output:
            dashboard = launch_dashboard([
                sys.executable, str(ROOT / "dashboard/server.py"),
                "--host", "127.0.0.1", "--port", str(http_port),
                "--listen-port", str(free_port(socket.SOCK_DGRAM)),
                "--send-port", str(free_port(socket.SOCK_DGRAM, host)),
                "--input-port", str(free_port(socket.SOCK_DGRAM)),
                "--stream-port", str(free_port(socket.SOCK_DGRAM)),
                "--osc-target", host, "--data-dir", data_root(str(state)),
                "--assets-dir", str(assets), "--patches-dir", str(patches),
                "--public-url", base,
            ], cwd=ROOT, stdout=output, stderr=subprocess.STDOUT)
            try:
                wait_http(base, dashboard)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport=viewport)
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(base + "#seats")
                    page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length > 0")
                    page.evaluate("""() => {
                        window.__sent = [];
                        const send = ws.send.bind(ws);
                        ws.send = (type, data) => { window.__sent.push([type, data]); return send(type, data); };
                    }""")
                    try:
                        yield page
                    finally:
                        browser.close()
            finally:
                stop(dashboard)


def facts(page):
    """Every marker and numeral box, the room and the box, in one evaluate."""
    return page.evaluate("""() => {
        const box = r => ({x: r.x, y: r.y, w: r.width, h: r.height});
        const svg = document.querySelector('#spatial').getBoundingClientRect();
        const room = document.querySelector('#spatial .room').getBoundingClientRect();
        const dots = [...document.querySelectorAll('#spatial g[data-seat-id] .element-dot')].map(dot => ({
          id: Number(dot.closest('g[data-seat-id]').dataset.seatId), ...box(dot.getBoundingClientRect())}));
        const numbers = [...document.querySelectorAll('#spatial .element-number')]
          .filter(n => n.getBoundingClientRect().width > 0)
          .map(n => box(n.getBoundingClientRect()));
        return {svg: box(svg), room: box(room), dots, numbers,
                viewBox: document.querySelector('#spatial').getAttribute('viewBox'),
                level: document.querySelector('#spatial').dataset.level};
    }""")


def overlaps(dots):
    """Pairs of different Seats whose markers (circles) overlap by more than half a pixel."""
    found = []
    for a, b in itertools.combinations(dots, 2):
        if a["id"] == b["id"]:
            continue
        distance = math.hypot(a["x"] + a["w"] / 2 - b["x"] - b["w"] / 2, a["y"] + a["h"] / 2 - b["y"] - b["h"] / 2)
        if distance < (a["w"] + b["w"]) / 2 - 0.5:
            found.append((a["id"], b["id"], round(distance, 1)))
    return found


def clear_of_edge(f):
    room, svg = f["room"], f["svg"]
    return min(room["x"] - svg["x"], room["y"] - svg["y"],
               svg["x"] + svg["w"] - room["x"] - room["w"], svg["y"] + svg["h"] - room["y"] - room["h"])


def centre(box):
    return box["x"] + box["w"] / 2, box["y"] + box["h"] / 2


def label_facts(page):
    """Shown labels and every marker, for the overlap checks."""
    return page.evaluate("""() => {
        const box = r => ({x: r.x, y: r.y, w: r.width, h: r.height});
        const labels = [...document.querySelectorAll('#spatial .seat-device-label')]
          .filter(n => n.style.display !== 'none' && n.getBoundingClientRect().width > 0)
          .map(n => ({id: Number(n.closest('g[data-seat-id]').dataset.seatId), text: n.textContent,
                      ...box(n.getBoundingClientRect())}));
        const dots = [...document.querySelectorAll('#spatial g[data-seat-id] .element-dot')].map(dot => ({
          id: Number(dot.closest('g[data-seat-id]').dataset.seatId), ...box(dot.getBoundingClientRect())}));
        return {labels, dots};
    }""")


def hits(a, b):
    return a["x"] < b["x"] + b["w"] and a["x"] + a["w"] > b["x"] and a["y"] < b["y"] + b["h"] and a["y"] + a["h"] > b["y"]


def label_clashes(found):
    """Label pairs that touch, and labels that cover a Seat's marker other than their own."""
    pairs = [(a["id"], b["id"]) for a, b in itertools.combinations(found["labels"], 2) if hits(a, b)]
    covered = [(label["id"], dot["id"]) for label in found["labels"] for dot in found["dots"]
               if dot["id"] != label["id"] and hits(label, dot)]
    return pairs, covered


def sent(page, kind):
    return [data for type_, data in page.evaluate("() => window.__sent") if type_ == kind]


def drag(page, start, end, steps=10):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=steps)
    page.mouse.up()


def main():
    failures = []
    errors = []

    def check(label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f" — {detail}" if detail and not condition else ""))
        if not condition:
            failures.append(label)

    def shot(page, name):
        if SHOTS:
            page.locator("#spatial-section").screenshot(path=os.path.join(SHOTS, name))

    # ---- the 29 x 64 m room, 54 Seats spaced like a long, narrow site ----------
    placed = lattice(5, 10, 3.9, 6.5, 8.0, 0.3, seed=14)[:50]
    placed[1] = [round(placed[0][0] + 2.45, 2), placed[0][1]]  # the closest pair, 2.45 m apart
    low, quartile, median, high = neighbour_stats(placed)
    check("the fixture's closest Seats sit 2.45 m apart and the median is 3.67 m, as in a real long site",
          2.44 <= low <= 2.5 and 3.6 <= median <= 3.75 and high <= 5.2, repr((low, quartile, median, high)))
    names = [f"Post {i}" if i % 3 == 0 else None for i in range(50)]
    with dashboard_page(room_fixture(29, 64, placed, unplaced=4, named=names),
                        {"width": 1440, "height": 1000}, errors) as page:
        page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length === 50")
        f = facts(page)
        check("29 x 64 m, 54 Seats: 50 are placed and drawn", len(f["dots"]) == 50, str(len(f["dots"])))
        smallest = min(min(d["w"], d["h"]) for d in f["dots"])
        check("every marker is at least 18 px across", smallest >= 18 - 0.01, f"smallest {smallest:.1f}")
        check("every ID numeral is at least 8 px tall and every marker shows one",
              len(f["numbers"]) == 50 and min(n["h"] for n in f["numbers"]) >= 8,
              repr((len(f["numbers"]), min((n["h"] for n in f["numbers"]), default=0))))
        check("no two Seats' markers overlap", overlaps(f["dots"]) == [], repr(overlaps(f["dots"])[:5]))
        check("the room keeps at least 24 px clear of the map's edge", clear_of_edge(f) >= 24, f"{clear_of_edge(f):.1f}")
        check("the viewBox has the map box's own aspect (no letterboxing)",
              abs(float(f["viewBox"].split()[2]) / float(f["viewBox"].split()[3]) - f["svg"]["w"] / f["svg"]["h"]) < 1e-3,
              f"{f['viewBox']} in {f['svg']}")
        check("the map takes touch-action: none",
              page.evaluate("getComputedStyle(document.querySelector('#spatial')).touchAction") == "none")
        shot(page, "markers-29x64-names-off.png")
        f = facts(page)  # a capture scrolls the page, so read the boxes again

        # A click 10 px outside a marker's edge selects that Seat, and creates none.
        leftmost = min(f["dots"], key=lambda d: d["x"])
        cx, cy = centre(leftmost)
        before = len(sent(page, "add_seat"))
        page.mouse.click(cx - leftmost["w"] / 2 - 10, cy)
        page.wait_for_function("id => selectedSeat === id", arg=leftmost["id"], timeout=5000)
        check("a click 10 px outside a marker's edge selects that Seat",
              page.evaluate("selectedSeat") == leftmost["id"] and len(sent(page, "add_seat")) == before,
              repr((page.evaluate("selectedSeat"), leftmost["id"])))

        # The selection: a ring of at least 3 px in --accent, a marker of at least 24 px, its ID showing.
        ring = page.evaluate("""() => {
            const ring = document.querySelector('#spatial .seat-map-ring');
            if (!ring) return null;
            const m = ring.getScreenCTM(), style = getComputedStyle(ring);
            const probe = document.createElement('i'); probe.style.color = 'var(--accent)';
            document.body.appendChild(probe);
            const accent = getComputedStyle(probe).color; probe.remove();
            const dot = ring.closest('g.element').querySelector('.element-dot').getBoundingClientRect();
            const number = ring.closest('g.element').querySelector('.element-number').getBoundingClientRect();
            return {width: parseFloat(style.strokeWidth) * Math.hypot(m.a, m.b), stroke: style.stroke, accent,
                    dot: dot.width, numberShown: number.width > 0 && number.height >= 8};
        }""")
        check("the selected Seat's ring is at least 3 px wide, in --accent",
              ring is not None and ring["width"] >= 2.99 and ring["stroke"] == ring["accent"], repr(ring))
        check("the selected Seat draws at least 24 px with its ID showing",
              ring is not None and ring["dot"] >= 24 - 0.01 and ring["numberShown"], repr(ring))
        check("the selected Seat is the last node, so it draws on top",
              page.evaluate("""() => { const nodes = [...document.querySelectorAll('#spatial g[data-seat-id]')];
                  return nodes[nodes.length - 1].classList.contains('selected'); }"""))
        page.evaluate("document.activeElement?.blur()")

        # A click that wobbles 3 px is a click, not a move.
        other = next(d for d in f["dots"][len(f["dots"]) // 2:] if d["id"] != leftmost["id"])
        ox, oy = centre(other)
        updates = len(sent(page, "update_seat"))
        page.mouse.move(ox, oy)
        page.mouse.down()
        page.mouse.move(ox + 3, oy, steps=3)
        page.mouse.up()
        page.wait_for_function("id => selectedSeat === id", arg=other["id"], timeout=5000)
        check("a click that wobbles 3 px sends no update_seat",
              len(sent(page, "update_seat")) == updates, repr(sent(page, "update_seat")[updates:]))

        # A drag past the slop moves the Seat to where the pointer is, in metres, to 0.01.
        mover = next(d for d in facts(page)["dots"] if d["id"] not in (leftmost["id"], other["id"]))
        mx, my = centre(mover)
        room = facts(page)["room"]
        target = (mx + 61, my + 37)
        drag(page, (mx, my), target)
        page.wait_for_function("n => window.__sent.filter(s => s[0] === 'update_seat').length > n", arg=updates, timeout=5000)
        move = sent(page, "update_seat")[-1]
        want = [round((target[0] - room["x"]) / room["w"] * 29, 2), round((target[1] - room["y"]) / room["h"] * 64, 2)]
        got = move["positions"][0]
        check("a dragged Seat sends the metre position under the pointer, to 0.01",
              move["id"] == mover["id"] and abs(got[0] - want[0]) <= 0.03 and abs(got[1] - want[1]) <= 0.03,
              repr((move, want)))

        # The map refits on resize; a heartbeat re-render changes nothing.
        # These measurements cover ordinary markers, with no hovered exception.
        page.mouse.move(0, 0)
        before = facts(page)
        page.evaluate("Spatial.render(installation, selectedSeat, selectSeat, ws, groupView())")
        after = facts(page)
        check("a heartbeat re-render changes nothing visible",
              json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True))
        page.set_viewport_size({"width": 1100, "height": 760})
        page.wait_for_timeout(300)
        resized = facts(page)
        check("resizing the window refits the room, still 24 px clear",
              resized["viewBox"] != before["viewBox"] and clear_of_edge(resized) >= 24
              and abs(centre(resized["room"])[0] - centre(resized["svg"])[0]) < 1.5
              and abs(centre(resized["room"])[1] - centre(resized["svg"])[1]) < 1.5,
              repr((resized["viewBox"], clear_of_edge(resized))))
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.wait_for_timeout(300)
        page.evaluate("document.activeElement?.blur(); selectSeat(null)")

        # Device names ticked: virtual devices give every third Seat a device name.
        page.evaluate("""() => {
            installation.devices = installation.devices || {};
            for (const seat of Object.values(installation.seats)) {
              if (!(seat.positions || []).length || seat.id % 2) continue;
              installation.devices[`virtual-${seat.id}`] = {virtual: true, seat_id: seat.id, online: true,
                hostname: `Device ${seat.id} north`, id: seat.id};
            }
            Spatial.deviceNames = true;
            Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());
        }""")
        check("at fit, with neighbours under 44 px apart, labels stay out and the IDs show",
              page.evaluate("document.querySelector('#spatial').dataset.level") in ("ids", "dots")
              and label_facts(page)["labels"] == [] and page.evaluate("selectedSeat") is None
              and page.evaluate("document.querySelectorAll('#spatial g.node.selected').length") == 0)
        shot(page, "markers-29x64-names-on.png")
        # The camera is the state 4-zoom-pan will move; three times fit gives neighbours 100+ px apart.
        page.evaluate("""() => {
            const c = Spatial.camera, box = document.querySelector('#spatial').getBoundingClientRect();
            c.fitted = false; c.scale *= 3.2; c.offset = [10 - 30 / c.scale, 10 - 30 / c.scale]; Spatial.layout();
        }""")
        found = label_facts(page)
        pairs, covered = label_clashes(found)
        check("zoomed to the labels level, labels show", page.evaluate("document.querySelector('#spatial').dataset.level") == "labels"
              and len(found["labels"]) > 3, f"{len(found['labels'])}")
        check("no two label boxes intersect, and none covers another Seat's marker",
              pairs == [] and covered == [], repr((pairs[:3], covered[:3])))
        page.evaluate("""() => { Spatial.deviceNames = false;
            Spatial.render(installation, selectedSeat, selectSeat, ws, groupView()); }""")
        check("a render keeps a camera that is no longer at fit",
              page.evaluate("Spatial.camera.fitted === false && document.querySelector('#spatial').dataset.level") == "labels")
        own = label_facts(page)
        check("with Device names unticked, a Seat's own name is its label, and a default name shows none",
              own["labels"] and all(l["text"].startswith("Post ") for l in own["labels"]), repr(own["labels"][:3]))

        # The listener's handle and collar are screen-sized (Bob, 2026-12-08).
        page.evaluate("""([listener]) => { installation.simulation = {active: true}; installation.listener = listener;
            Spatial.render(installation, selectedSeat, selectSeat, ws, groupView()); }""", [LISTENER])
        listener = page.evaluate("""() => {
            const c = n => { const r = document.querySelector(n).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, r.width]; };
            const body = c('.listener-body'), tip = c('.listener-tip'), collar = c('.listener-collar');
            return {handle: Math.hypot(tip[0] - body[0], tip[1] - body[1]), collar: collar[2] / 2};
        }""")
        check("the listener's handle draws about 60 px long and its collar 30 px in this 64 m room",
              abs(listener["handle"] - 60) <= 1.5 and abs(listener["collar"] - 30) <= 1.5, repr(listener))

        # Point handles and the origin mark are screen-sized, falloff stays in metres.
        page.evaluate("""() => { installation.simulation = {active: false};
            installation.points = {0: {id: 0, x: 14, y: 30, r: 4, falloff: 1}};
            Spatial.render(installation, selectedSeat, selectSeat, ws, groupView()); }""")
        point = page.evaluate("""() => {
            const handle = document.querySelector('#spatial .point-handle').getBoundingClientRect();
            const field = document.querySelector('#spatial .point-radius').getBoundingClientRect();
            const room = document.querySelector('#spatial .room').getBoundingClientRect();
            const origin = document.querySelector('#spatial .space-origin circle').getBoundingClientRect();
            return {handle: handle.width, field: field.width, metre: room.width / 29, origin: origin.width};
        }""")
        check("a point handle is about 24 px, its falloff circle stays in metres, the origin mark is screen-sized",
              abs(point["handle"] - 24) <= 1.5 and abs(point["field"] - 8 * point["metre"]) <= 1.5
              and abs(point["origin"] - 10) <= 1.5, repr(point))
        page.evaluate("""() => { installation.points = {};
            Spatial.render(installation, selectedSeat, selectSeat, ws, groupView()); }""")

    # ---- the 10 x 8 m room that used to look right: 26 px, no bigger -------------
    small = [[2.0, 2.0], [7.5, 2.5], [3.0, 6.0], [8.0, 6.5]]
    with dashboard_page(room_fixture(10, 8, small, named=["Door", "Stage", "Bar", "Desk"]),
                        {"width": 1440, "height": 1000}, errors) as page:
        page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length === 4")
        f = facts(page)
        sizes = [d["w"] for d in f["dots"]]
        check("10 x 8 m, 4 Seats: markers are 26 px, no bigger", all(abs(s - 26) < 0.5 for s in sizes), repr(sizes))
        check("10 x 8 m: IDs show and the room keeps 24 px clear",
              len(f["numbers"]) == 4 and clear_of_edge(f) >= 24, repr((len(f["numbers"]), clear_of_edge(f))))
        found = label_facts(page)
        pairs, covered = label_clashes(found)
        check("10 x 8 m: each Seat's own name labels it, clear of every other label and marker",
              sorted(l["text"] for l in found["labels"]) == ["Bar", "Desk", "Door", "Stage"]
              and pairs == [] and covered == [], repr(found["labels"]))
        shot(page, "markers-10x8.png")

    # ---- 60 x 60 m, 500 Seats, a small window -----------------------------------
    crowd = lattice(25, 20, 2.3, 3.0, 4.0, 0.25, seed=3)
    with dashboard_page(room_fixture(60, 60, crowd), {"width": 1280, "height": 800}, errors) as page:
        page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length === 500", timeout=20000)
        f = facts(page)
        smallest = min(min(d["w"], d["h"]) for d in f["dots"])
        check("60 x 60 m, 500 Seats: markers are at least 8 px", smallest >= 8 - 0.01, f"smallest {smallest:.1f}")
        check("60 x 60 m: the room keeps 24 px clear", clear_of_edge(f) >= 24, f"{clear_of_edge(f):.1f}")
        check("60 x 60 m: at this size the markers are dots, with no numerals while nothing is selected",
              len(f["numbers"]) == 0 and f["level"] == "dots",
              repr((len(f["numbers"]), f["level"])))
        pick = f["dots"][len(f["dots"]) // 2]
        page.mouse.click(*centre(pick))
        page.wait_for_function("id => selectedSeat === id", arg=pick["id"], timeout=5000)
        selected = page.evaluate("""() => {
            const g = document.querySelector('#spatial g.node.selected');
            const dot = g.querySelector('.element-dot').getBoundingClientRect();
            const number = g.querySelector('.element-number').getBoundingClientRect();
            return {dot: dot.width, number: number.height, shown: number.width > 0};
        }""")
        check("60 x 60 m: the selected Seat draws at least 24 px with its ID showing",
              selected["dot"] >= 24 - 0.01 and selected["shown"] and selected["number"] >= 8, repr(selected))
        shot(page, "markers-60x60-500.png")

    check("no page errors", not errors, repr(errors))
    if failures:
        raise SystemExit(f"{len(failures)} marker check(s) failed")
    print("Seats map marker checks passed")


if __name__ == "__main__":
    main()
