"""Real dashboard: the Seats map's UNPLACED tray is an HTML strip of chips.

Unplaced Seats used to be nodes inside the drawing, in metres, below the room
(81-seats-tab/1-unplaced-tray-wraps kept them on screen). They are now 28 px
chips in `#seat-tray` under the map, so the drawing holds only the room and
chips keep their size in a room of any size (seats-map-large/1-tray-strip).
The journey keeps its old intent: every unplaced Seat is reachable, a drag in
places, a drag out unplaces, and the page holds at 390 px.
"""
from dashboard_process import launch_dashboard
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright
from verify_log_destination import free_port, physical_host, wait_http, stop, write_fixture, ROOT
from project_fixture import data_root

UNPLACED = 15
ROOM_W, ROOM_D = 10, 8
SHOTS = os.environ.get("BOPOS_SHOTS")


def write_tray_fixture(root):
    patches, assets, state, manifest = write_fixture(root)
    data = json.loads(Path(state).read_text(encoding="utf-8"))
    data["room"] = {"width": ROOM_W, "depth": ROOM_D, "origin": [0, 0]}
    data["seats"] = {
        str(seat): {"id": seat, "name": f"Seat {seat}", "bound": None,
                    "positions": [], "params": {}}
        for seat in range(UNPLACED)}
    Path(state).write_text(json.dumps(data), encoding="utf-8")
    return patches, assets, state


def chip_facts(page):
    """One evaluate for every chip's size, text and whether the strip holds it."""
    return page.evaluate("""() => {
        const strip = document.querySelector('#seat-tray').getBoundingClientRect();
        return [...document.querySelectorAll('#seat-tray .seat-map-chip')].map(chip => {
          const r = chip.getBoundingClientRect();
          return {id: chip.dataset.seatId, text: chip.textContent.trim(), w: r.width, h: r.height,
                  inside: r.left >= strip.left && r.right <= strip.right
                          && r.top >= strip.top && r.bottom <= strip.bottom};
        });
    }""")


def centre(box):
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(*end, steps=10)
    page.mouse.up()


def rect(page, selector):
    """A box read in one evaluate, so a heartbeat re-render cannot detach it mid-read."""
    page.wait_for_selector(selector, state="attached", timeout=5000)
    box = page.evaluate("""selector => {
        const node = document.querySelector(selector);
        if (!node) return null;
        const r = node.getBoundingClientRect();
        return {x: r.x, y: r.y, width: r.width, height: r.height};
    }""", selector)
    if box is None:
        raise AssertionError(f"{selector} vanished while being measured")
    return box


def marker_box(page, seat):
    return rect(page, f'#spatial g[data-seat-id="{seat}"] .element-dot')


def chip_box(page, seat):
    return rect(page, f'#seat-tray .seat-map-chip[data-seat-id="{seat}"]')


def sent(page):
    return page.evaluate("() => window.__sent")


def main():
    failures = []

    def check(label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f" — {detail}" if detail and not condition else ""))
        if not condition:
            failures.append(label)

    with tempfile.TemporaryDirectory(prefix="bopos-tray-") as root:
        patches, assets, state = write_tray_fixture(root)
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
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(base + "#seats")
                    page.wait_for_function(
                        "n => document.querySelectorAll('#seat-tray .seat-map-chip').length === n",
                        arg=UNPLACED)
                    page.evaluate("""() => {
                        window.__sent = [];
                        const send = ws.send.bind(ws);
                        ws.send = (type, data) => { window.__sent.push([type, data]); return send(type, data); };
                    }""")

                    chips = chip_facts(page)
                    check("#seat-tray holds a chip for each of the 15 unplaced Seats",
                          len(chips) == UNPLACED, f"{len(chips)} chips")
                    check("every chip is at least 28 px each way",
                          all(c["w"] >= 28 and c["h"] >= 28 for c in chips), repr([(c["id"], c["w"], c["h"]) for c in chips if c["w"] < 28 or c["h"] < 28]))
                    chip_tips = page.evaluate("""() => [...document.querySelectorAll('#seat-tray .seat-map-chip')]
                                                       .map(c => c.getAttribute('data-tip'))""")
                    check("every chip's tooltip says only 'unassigned' for an unbound Seat",
                          chip_tips and all(t == "unassigned" for t in chip_tips), repr(chip_tips[:3]))
                    chip = page.locator('#seat-tray .seat-map-chip').first
                    chip.scroll_into_view_if_needed()
                    chip.hover()
                    page.wait_for_function("document.querySelector('#tip-bubble')?.hidden === false", timeout=200)
                    check("a chip's tooltip shows at once on hover (under Tip's 350 ms delay)", True)
                    page.mouse.move(0, 0)
                    check("every chip shows its Seat id",
                          all(c["text"] == c["id"] for c in chips), repr([(c["id"], c["text"]) for c in chips]))
                    check("the drawing holds no node for an unplaced Seat",
                          page.evaluate("""() => document.querySelectorAll('#spatial g[data-seat-id]').length
                                                 + document.querySelectorAll('#spatial .tray, #spatial .tray-label').length""") == 0)
                    # 2-screen-markers: the viewBox is the map's own box, so "only the room" now
                    # reads as the room filling it with 30 px clear, and no room for a tray.
                    fit = page.evaluate("""() => {
                        const svg = document.querySelector('#spatial').getBoundingClientRect();
                        const room = document.querySelector('#spatial .room').getBoundingClientRect();
                        return {left: room.left - svg.left, top: room.top - svg.top,
                                right: svg.right - room.right, bottom: svg.bottom - room.bottom};
                    }""")
                    check("the drawing holds only the room, fitted with 30 px clear",
                          min(fit.values()) >= 29.5 and abs(fit["left"] - fit["right"]) < 1.5
                          and abs(fit["top"] - fit["bottom"]) < 1.5, repr(fit))
                    check("at 1440 px every chip lies inside the strip",
                          all(c["inside"] for c in chips), repr([c["id"] for c in chips if not c["inside"]]))
                    if SHOTS:
                        page.evaluate("document.querySelector('#seat-tray').scrollIntoView({block: 'center'})")
                        page.screenshot(path=os.path.join(SHOTS, "tray-desktop.png"))

                    page.set_viewport_size({"width": 390, "height": 844})
                    page.wait_for_timeout(150)
                    check("no horizontal scroll at 390 px",
                          page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    reached = page.evaluate("""() => {
                        const strip = document.querySelector('#seat-tray .seat-map-chips');
                        return [...strip.querySelectorAll('.seat-map-chip')].map(chip => {
                          chip.scrollIntoView({block: 'nearest', inline: 'nearest'});
                          const box = strip.getBoundingClientRect(), r = chip.getBoundingClientRect();
                          return r.left >= box.left - 0.5 && r.right <= box.right + 0.5 ? null : chip.dataset.seatId;
                        }).filter(id => id !== null);
                    }""")
                    check("at 390 px scrolling the strip brings every chip into view",
                          reached == [], repr(reached))
                    check("scrolling the strip did not scroll the page sideways",
                          page.evaluate("document.documentElement.scrollWidth <= innerWidth && scrollX === 0"))
                    if SHOTS:
                        page.evaluate("document.querySelector('#seat-tray .seat-map-chips').scrollLeft = 0")
                        page.evaluate("document.querySelector('#seat-tray').scrollIntoView({block: 'center'})")
                        page.screenshot(path=os.path.join(SHOTS, "tray-390.png"))
                    page.set_viewport_size({"width": 1440, "height": 1000})
                    page.wait_for_timeout(150)
                    page.evaluate("document.querySelector('#seat-tray').scrollIntoView({block: 'center'})")

                    # Chip onto the middle of the floor: one position there, Seat selected.
                    seat = UNPLACED - 1
                    room = rect(page, "#spatial .room")
                    middle = centre(room)
                    chip = chip_box(page, seat)
                    drag(page, centre(chip), middle)
                    page.wait_for_function(
                        "id => (installation.seats[id]?.positions || []).length === 1", arg=str(seat))
                    update = [d for t, d in sent(page) if t == "update_seat" and d["id"] == seat][-1]
                    check("a chip dragged to the middle of the room sends update_seat with one position there",
                          len(update["positions"]) == 1
                          and abs(update["positions"][0][0] - ROOM_W / 2) < 0.2
                          and abs(update["positions"][0][1] - ROOM_D / 2) < 0.2, repr(update))
                    check("the Seat ends selected", page.evaluate("selectedSeat") == seat,
                          repr(page.evaluate("selectedSeat")))
                    check("the placed Seat's chip leaves the strip",
                          len(chip_facts(page)) == UNPLACED - 1)

                    # Marker onto the strip: that element is removed.
                    marker = marker_box(page, seat)
                    strip = rect(page, "#seat-tray")
                    drag(page, centre(marker), centre(strip))
                    page.wait_for_function(
                        "id => (installation.seats[id]?.positions || []).length === 0", arg=str(seat))
                    update = [d for t, d in sent(page) if t == "update_seat" and d["id"] == seat][-1]
                    check("a marker dragged onto the strip sends update_seat with that element removed",
                          update["positions"] == [], repr(update))
                    page.wait_for_function(
                        "n => document.querySelectorAll('#seat-tray .seat-map-chip').length === n", arg=UNPLACED)
                    check("its chip is back in the strip", True)

                    # Placed marker dropped outside the room, off the strip: on the wall.
                    drag(page, centre(chip_box(page, seat)), middle)
                    page.wait_for_function(
                        "id => (installation.seats[id]?.positions || []).length === 1", arg=str(seat))
                    marker = marker_box(page, seat)
                    room = rect(page, "#spatial .room")
                    outside = (room["x"] - 20, centre(marker)[1])
                    drag(page, centre(marker), outside)
                    page.wait_for_function(
                        "id => installation.seats[id].positions[0][0] === 0", arg=str(seat))
                    update = [d for t, d in sent(page) if t == "update_seat" and d["id"] == seat][-1]
                    check("a marker dropped outside the room but off the strip stays placed, on the wall",
                          len(update["positions"]) == 1 and update["positions"][0][0] == 0
                          and 0 < update["positions"][0][1] < ROOM_D, repr(update))

                    # The same drop for a chip, below the room's left wall.
                    other = UNPLACED - 2
                    chip = chip_box(page, other)
                    drag(page, centre(chip), (room["x"] - 20, room["y"] + room["height"] * 0.25))
                    page.wait_for_function(
                        "id => (installation.seats[id]?.positions || []).length === 1", arg=str(other))
                    check("a chip dropped outside the room lands on the nearest wall",
                          page.evaluate("id => installation.seats[id].positions[0][0]", str(other)) == 0)

                    # A chip drag that loses pointer capture without a cancel ends as a cancel:
                    # no ghost stays behind and the map still takes a later render.
                    held = centre(chip_box(page, 0))
                    page.mouse.move(*held)
                    page.mouse.down()
                    page.mouse.move(held[0] + 40, held[1] - 60, steps=5)
                    page.wait_for_selector(".seat-map-ghost", state="attached", timeout=5000)
                    page.evaluate("""() => document.querySelector('#seat-tray .seat-map-chip[data-seat-id="0"]')
                        .dispatchEvent(new PointerEvent('lostpointercapture', {bubbles: true, pointerId: 1}))""")
                    check("a chip drag that loses pointer capture leaves no ghost",
                          page.evaluate("document.querySelectorAll('.seat-map-ghost').length") == 0)
                    page.evaluate("""() => {
                        installation.seats[0].positions = [[2, 2]];
                        Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());
                    }""")
                    check("a later render still updates the map after the lost capture",
                          page.evaluate("""() => document.querySelectorAll(
                              '#spatial g[data-seat-id="0"] .element-dot').length""") == 1)
                    page.mouse.up()
                    check("the strip is no longer armed after the lost capture",
                          page.evaluate("""() => !document.querySelector('#seat-tray')
                              .classList.contains('seat-map-armed')"""))

                    # Without the strip a Seat drag still completes.
                    # Review finding 2: a chip released off the map (and off the strip) cancels.
                    page.evaluate("document.querySelector('#seat-tray').scrollIntoView({block: 'center'})")
                    off = page.evaluate("""() => {
                        const boxes = ['#spatial', '#seat-tray'].map(s => document.querySelector(s).getBoundingClientRect());
                        const spots = [[5, 5], [innerWidth - 5, 5], [5, innerHeight - 5], [innerWidth - 5, innerHeight - 5]];
                        return spots.find(([x, y]) => boxes.every(b => x < b.left || x > b.right || y < b.top || y > b.bottom));
                    }""")
                    check("a point exists off both the map and the strip", off is not None)
                    drag(page, centre(chip_box(page, 3)), tuple(off))
                    page.wait_for_timeout(300)
                    check("a chip released off the map places nothing",
                          not [d for t, d in sent(page) if t == "update_seat" and d["id"] == 3]
                          and page.evaluate("installation.seats[3].positions.length") == 0
                          and page.evaluate("document.querySelectorAll('.seat-map-ghost').length") == 0
                          and page.evaluate("document.querySelector('#seat-tray .seat-map-chip[data-seat-id=\"3\"]') !== null"))

                    # Review finding 4: Enter on a chip keeps keyboard focus on that chip.
                    page.evaluate("document.querySelector('#seat-tray .seat-map-chip[data-seat-id=\"4\"]').focus()")
                    page.keyboard.press("Enter")
                    page.wait_for_function("selectedSeat === 4")
                    page.wait_for_timeout(100)
                    check("Enter on a chip keeps focus on the same chip",
                          page.evaluate("document.activeElement?.dataset?.seatId") == "4",
                          repr(page.evaluate("document.activeElement?.tagName")))

                    # Review finding 6: touch can scroll the strip.
                    check("a chip lets a finger scroll the strip sideways",
                          page.evaluate("getComputedStyle(document.querySelector('#seat-tray .seat-map-chip')).touchAction") == "pan-x")

                    # Review finding 7: a hovered list row does not turn its chip grey.
                    page.locator('#assigned .device-row[data-seat-id="6"] small').hover()
                    page.wait_for_function("Spatial.hoveredSeat === 6")
                    shade = page.evaluate("""() => { const c = document.querySelector('#seat-tray .seat-map-chip[data-seat-id="6"]');
                        return [c.classList.contains('seat-map-hover'), getComputedStyle(c).backgroundColor]; }""")
                    check("a hovered Seat's chip keeps its colour", shade == [True, "rgb(69, 212, 131)"], repr(shade))
                    page.mouse.move(2, 2)
                    page.evaluate("document.querySelector('#seat-tray').scrollIntoView({block: 'center'})")

                    page.evaluate("document.querySelector('#seat-tray').remove()")
                    marker = marker_box(page, seat)
                    before = page.evaluate("id => JSON.stringify(installation.seats[id].positions)", str(seat))
                    drag(page, centre(marker), (middle[0] + 60, middle[1] + 40))
                    page.wait_for_function(
                        "([id, before]) => JSON.stringify(installation.seats[id].positions) !== before",
                        arg=[str(seat), before])
                    check("with #seat-tray absent a Seat drag still completes", True)
                    check("the map emitted no page errors", not errors, repr(errors))
                    browser.close()
            finally:
                stop(dashboard)
    if failures:
        raise SystemExit(f"{len(failures)} tray check(s) failed")
    print("Unplaced tray checks passed")


if __name__ == "__main__":
    main()
