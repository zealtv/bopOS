"""Real dashboard: the Seats tab fills the window and shares it between the map and the sidebar.

The tab used to be a page-height column with the map's width fixed at the tab's
60% and the list capped at 432 px, so a 29 x 64 m room drew a quarter of the
window. Now a strip across the top holds the title, room fields and points row;
the tab fills the window below the tab bar; the map column takes the width the
room's aspect needs; the list and the Seat workspace scroll inside themselves;
and a narrow or short window stacks, with the map card sticking
(seats-map-large/3-workspace-layout). Set BOPOS_SHOTS to a directory to also
save captures.
"""
import os
import sys

from verify_seats_map_markers import dashboard_page, room_fixture, lattice

SHOTS = os.environ.get("BOPOS_SHOTS")
failures = []


def check(ok, message):
    if not ok:
        failures.append(message)
        print("FAIL", message)


def positions_for(width, depth, count):
    """A lattice that fits the room, 3 m pitch, `count` Seats at most."""
    columns = max(1, int((width - 4) // 3))
    rows = max(1, int((depth - 4) // 3))
    return lattice(columns, rows, 3.0, 2.0, 2.0, 0.3, 7)[:count]


FACTS = """() => {
  const rect = el => { const r = el.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height, b: r.bottom, r: r.right}; };
  const doc = document.scrollingElement;
  const tab = document.querySelector('#tab-seats');
  const q = s => document.querySelector(s);
  const scrolls = el => el.scrollHeight > el.clientHeight + 1;
  return {
    docScroll: doc.scrollHeight - doc.clientHeight, docScrollX: doc.scrollWidth - doc.clientWidth,
    layout: tab.dataset.layout, tab: rect(tab), tabScrolls: scrolls(tab),
    strip: rect(q('#tab-seats .seats-strip')), section: rect(q('#spatial-section')),
    svg: rect(q('#spatial')), room: rect(q('#spatial .room')),
    side: rect(q('#tab-seats .seat-sidebar')), list: rect(q('#assigned')), detail: rect(q('#seat-detail')),
    listScrolls: scrolls(q('#assigned')), detailScrolls: scrolls(q('#seat-detail')),
    listOverflow: getComputedStyle(q('#assigned')).overflowY, detailOverflow: getComputedStyle(q('#seat-detail')).overflowY,
    vh: innerHeight, vw: innerWidth,
    fields: ['room-w', 'room-d', 'origin-x', 'origin-y'].map(id => rect(document.getElementById(id))),
  };
}"""


def settle(page):
    page.wait_for_timeout(250)


def select_seat(page, seat_id):
    page.locator(f"#assigned .device-row[data-seat-id='{seat_id}'] small").click(timeout=5000)
    page.wait_for_function("() => document.querySelector('#seat-detail .seat-inspector-section')", timeout=8000)
    settle(page)


def run_room(name, width, depth, viewport, seats=54):
    write = room_fixture(width, depth, positions_for(width, depth, seats), unplaced=2)
    errors = []
    vw, vh = viewport
    with dashboard_page(write, {"width": vw, "height": vh}, errors) as page:
        page.set_viewport_size({"width": vw, "height": vh})
        select_seat(page, 3)
        f = page.evaluate(FACTS)
        tag = f"{name} {vw}x{vh}"
        check(f["docScroll"] <= 1, f"{tag}: the document scrolls by {f['docScroll']}")
        check(f["docScrollX"] <= 0, f"{tag}: the document scrolls sideways")
        check(f["listOverflow"] in ("auto", "scroll"), f"{tag}: #assigned does not scroll inside itself")
        check(f["detailOverflow"] in ("auto", "scroll"), f"{tag}: #seat-detail does not scroll inside itself")
        check(f["svg"]["b"] <= f["vh"] and f["svg"]["y"] >= 0, f"{tag}: #spatial is not fully in view {f['svg']}")
        if SHOTS:   # what an operator first sees: list and workspace at the top
            page.screenshot(path=os.path.join(SHOTS, f"layout-{name}-{vw}x{vh}.png"))
        # The workspace scrolled to its end leaves the map where it was.
        page.evaluate("() => { const d = document.querySelector('#seat-detail'); d.scrollTop = d.scrollHeight;"
                      " const a = document.querySelector('#assigned'); a.scrollTop = a.scrollHeight; }")
        after = page.evaluate(FACTS)
        check(after["svg"]["b"] <= after["vh"] and after["svg"]["y"] >= 0, f"{tag}: #spatial left the view after scrolling the workspace")
        check(after["docScroll"] <= 1, f"{tag}: scrolling the workspace scrolled the page")
        check(f["layout"] == "side", f"{tag}: layout is {f['layout']}, expected side")
        if f["detail"]["w"] and f["side"]["w"] >= 700:
            check(f["detail"]["x"] >= f["list"]["r"] - 1 and f["detail"]["y"] < f["list"]["b"],
                  f"{tag}: the sidebar is {f['side']['w']:.0f} px but list and workspace are not side by side")
        if f["side"]["w"] < 700:
            rows = page.evaluate("() => { const l = document.querySelector('#assigned').getBoundingClientRect();"
                                 " return [...document.querySelectorAll('#assigned .device-row')]"
                                 ".filter(r => { const b = r.getBoundingClientRect(); return b.top >= l.top - 1 && b.bottom <= l.bottom + 1; }).length; }")
            free = page.evaluate("() => document.querySelector('#seat-sidebar-panel').getBoundingClientRect().height")
            check(f["list"]["h"] >= 0.4 * free,
                  f"{tag}: the stacked list is {f['list']['h']:.0f} px of {free:.0f} px free")
            check(f["detail"]["h"] >= 0.35 * free,
                  f"{tag}: the stacked workspace is {f['detail']['h']:.0f} px of {free:.0f} px free")
            need = 4 if vh >= 900 else 3
            check(rows >= need, f"{tag}: only {rows} list rows show, expected {need}")
        room, svg = f["room"], f["svg"]
        if width < depth:
            check(room["h"] >= 0.85 * svg["h"], f"{tag}: room draws {room['h'] / svg['h']:.0%} of the map's height")
            check(room["x"] - svg["x"] <= 80 and svg["r"] - room["r"] <= 80,
                  f"{tag}: {room['x'] - svg['x']:.0f} / {svg['r'] - room['r']:.0f} px of empty card beside the room")
        else:
            check(room["w"] >= 0.85 * svg["w"], f"{tag}: room draws {room['w'] / svg['w']:.0%} of the map's width")
        check(not errors, f"{tag}: page errors {errors}")


def run_stacked(name, width, depth, viewport, seats=54):
    write = room_fixture(width, depth, positions_for(width, depth, seats), unplaced=2)
    errors = []
    vw, vh = viewport
    with dashboard_page(write, {"width": vw, "height": vh}, errors) as page:
        select_seat(page, 3)
        f = page.evaluate(FACTS)
        tag = f"{name} {vw}x{vh}"
        check(f["layout"] == "stack", f"{tag}: layout is {f['layout']}, expected stack")
        check(f["docScrollX"] <= 0, f"{tag}: sideways scroll")
        page.evaluate("() => { const t = document.querySelector('#tab-seats'); t.scrollTop = t.scrollHeight; }")
        settle(page)
        g = page.evaluate(FACTS)
        check(g["tabScrolls"] and g["section"]["y"] >= -1 and g["section"]["y"] < g["vh"] / 2,
              f"{tag}: the map card is not stuck in view after scrolling {g['section']}")
        # The room and origin fields still make a 2 x 2 grid at phone width.
        if vw <= 500:
            xs = sorted({round(r["x"]) for r in g["fields"]}), sorted({round(r["y"]) for r in f["fields"]})
            check(len(xs[0]) == 2 and len(xs[1]) == 2, f"{tag}: the fields are not a 2 x 2 grid {xs}")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"layout-{name}-{vw}x{vh}-stacked.png"))
        check(not errors, f"{tag}: page errors {errors}")


def run_dock():
    """The Monitor dock opened taller shrinks the tab; under 420 px the page scrolls."""
    write = room_fixture(29, 64, positions_for(29, 64, 54), unplaced=2)
    errors = []
    with dashboard_page(write, {"width": 1440, "height": 900}, errors) as page:
        select_seat(page, 3)
        base = page.evaluate(FACTS)
        page.evaluate("() => document.body.style.setProperty('--monitor-reserved-height', '300px')")
        settle(page)
        tall = page.evaluate(FACTS)
        check(tall["tab"]["h"] < base["tab"]["h"] - 200, "dock: the tab did not shrink with the dock")
        check(tall["tab"]["b"] <= tall["vh"] - 299, f"dock: the tab runs under the dock {tall['tab']}")
        check(tall["docScroll"] <= 1, "dock: the page scrolls while the tab is still 420 px or more")
        page.evaluate("() => document.body.style.setProperty('--monitor-reserved-height', '640px')")
        settle(page)
        short = page.evaluate(FACTS)
        check(short["tab"]["h"] >= 419, f"dock: the tab is {short['tab']['h']} px under its 420 px floor")
        check(short["docScroll"] > 0, "dock: the page does not scroll under 420 px of tab")
        check(not errors, f"dock: page errors {errors}")


def run_groups():
    write = room_fixture(29, 64, positions_for(29, 64, 54), unplaced=0)
    errors = []
    with dashboard_page(write, {"width": 1440, "height": 900}, errors) as page:
        page.click("#group-sidebar-tab")
        panel = page.evaluate("""() => { const p = document.querySelector('#group-sidebar-panel');
          const r = p.getBoundingClientRect(), s = document.querySelector('#tab-seats .seat-sidebar').getBoundingClientRect();
          return {overflowY: getComputedStyle(p).overflowY, bottom: r.bottom, sideBottom: s.bottom}; }""")
        check(panel["overflowY"] in ("auto", "scroll"), "groups: the panel does not scroll inside the sidebar")
        check(panel["bottom"] <= panel["sideBottom"] + 1, "groups: the panel runs outside the sidebar")
        check(not errors, f"groups: page errors {errors}")


def drag_divider(page, to_x):
    box = page.locator("#seats-divider").bounding_box()
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] / 2, y)
    page.mouse.down()
    page.mouse.move(to_x, y, steps=8)
    page.mouse.up()
    settle(page)


def run_divider():
    """The divider between the map and the sidebar (seats-map-large/7-tour/2-map-divider)."""
    write = room_fixture(80, 30, positions_for(80, 30, 54), unplaced=2)
    errors = []
    vw, vh = 1440, 900
    with dashboard_page(write, {"width": vw, "height": vh}, errors) as page:
        select_seat(page, 3)
        base = page.evaluate(FACTS)
        check(base["layout"] == "side", "divider: not side by side")
        div = page.locator("#seats-divider")
        check(div.is_visible(), "divider: not shown side by side")
        check(page.evaluate("() => localStorage.getItem('bopos.seats.mapFraction')") is None,
              "divider: a width is stored before any drag")
        # Drag left: the map narrows and the room draws smaller; drag right: both grow back.
        box = div.bounding_box()
        drag_divider(page, box["x"] - 400)
        narrow = page.evaluate(FACTS)
        check(narrow["section"]["w"] <= base["section"]["w"] - 300, f"divider: dragging left left the map {narrow['section']['w']} px (was {base['section']['w']})")
        check(narrow["room"]["w"] < base["room"]["w"] - 200, "divider: the room did not draw smaller in a narrower map")
        check(narrow["side"]["w"] >= 379, f"divider: sidebar {narrow['side']['w']} px")
        box = div.bounding_box()
        drag_divider(page, box["x"] + 250)
        wide = page.evaluate(FACTS)
        check(wide["section"]["w"] >= narrow["section"]["w"] + 200, "divider: dragging right did not widen the map")
        check(wide["room"]["w"] > narrow["room"]["w"] + 100, "divider: the room did not draw larger in a wider map")
        # Persists across a reload.
        page.reload()
        page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length > 0")
        settle(page)
        again = page.evaluate(FACTS)
        check(abs(again["section"]["w"] - wide["section"]["w"]) <= 2, f"divider: width {again['section']['w']} after reload, was {wide['section']['w']}")
        # Clamps: far right keeps the sidebar at 380, far left keeps the map at 320.
        drag_divider(page, vw - 5)
        far = page.evaluate(FACTS)
        check(far["side"]["w"] >= 379, f"divider: dragged far right the sidebar is {far['side']['w']} px")
        box = div.bounding_box()
        drag_divider(page, 5)
        near = page.evaluate(FACTS)
        check(near["section"]["w"] >= 319, f"divider: dragged far left the map is {near['section']['w']} px")
        # A smaller window clamps the stored fraction afresh.
        drag_divider(page, vw - 5)
        page.set_viewport_size({"width": 1000, "height": vh})
        settle(page)
        small = page.evaluate(FACTS)
        check(small["layout"] == "side" and small["side"]["w"] >= 379 and small["section"]["w"] >= 319,
              f"divider: after resizing, side {small['side']['w']} map {small['section']['w']}")
        page.set_viewport_size({"width": vw, "height": vh})
        settle(page)
        # Keyboard: arrows nudge, Shift nudges more.
        div.focus()
        before = page.evaluate(FACTS)["section"]["w"]
        page.keyboard.press("ArrowLeft")
        settle(page)
        one = page.evaluate(FACTS)["section"]["w"]
        check(one < before - 10, "divider: ArrowLeft did not narrow the map")
        page.keyboard.press("Shift+ArrowLeft")
        settle(page)
        check(page.evaluate(FACTS)["section"]["w"] < one - 50, "divider: Shift+ArrowLeft did not nudge further")
        check(page.evaluate("() => document.querySelector('#seats-divider').dataset.tip").startswith("Drag"),
              "divider: no Tip")
        # Double-click returns to the aspect-driven default.
        div.dblclick()
        settle(page)
        reset = page.evaluate(FACTS)
        check(abs(reset["section"]["w"] - base["section"]["w"]) <= 2, f"divider: double-click gave {reset['section']['w']}, default {base['section']['w']}")
        check(page.evaluate("() => localStorage.getItem('bopos.seats.mapFraction')") is None,
              "divider: the stored width survives a double-click")
        check(not errors, f"divider: page errors {errors}")
    # Stacked: no divider.
    errors = []
    write = room_fixture(80, 30, positions_for(80, 30, 54), unplaced=2)
    with dashboard_page(write, {"width": 390, "height": 844}, errors) as page:
        check(not page.locator("#seats-divider").is_visible(), "divider: shown in the stacked layout")


run_room("29x64", 29, 64, (2576, 1348))
run_room("29x64", 29, 64, (1440, 900))
run_room("29x64", 29, 64, (1180, 820))
run_room("80x30", 80, 30, (2576, 1348))
run_room("80x30", 80, 30, (1440, 900))
run_room("80x30", 80, 30, (1180, 820))
run_stacked("80x30", 80, 30, (820, 1180))
run_stacked("29x64", 29, 64, (390, 844))
run_stacked("80x30", 80, 30, (390, 844))
run_dock()
run_groups()
run_divider()

if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("Seats layout checks passed")
