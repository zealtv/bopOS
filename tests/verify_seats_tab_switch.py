"""Real dashboard: from the Seats tab, clicking another tab always switches to it.

Report (2026-12-14): sometimes, on Seats, clicking another tab left the page on
Seats; a refresh cured it. The cause found: a narrow or short window stacks the
Seats tab (`data-layout="stack"`), and `.seats-tab[data-layout="stack"]
{display: block}` in seats-map.css tied `.tab-panel[hidden] {display: none}` in
style.css on specificity and won by loading later. The Seats panel kept its full
height above the chosen tab's panel, so the switch happened out of sight below
the fold. A reload on another tab never stacked Seats, so it looked fine again.

The journey runs 52 Seats in both layouts, clicks each other tab with a real
mouse, and checks the Seats panel is gone and the chosen panel sits under the
tab bar. Set BOPOS_SHOTS to a directory to also save captures.
"""
import os

from verify_seats_map_markers import dashboard_page, room_fixture, lattice

SHOTS = os.environ.get("BOPOS_SHOTS")
OTHER_TABS = ["devices", "show", "control", "patches", "assets", "osc", "settings"]

# A console probe, run after each click: which tab is active and what shows.
PROBE = """name => {
  const seats = document.querySelector('[data-tab-panel="seats"]');
  const chosen = document.querySelector(`[data-tab-panel="${name}"]`);
  const bar = document.querySelector('#primary-tabs').getBoundingClientRect();
  return {
    activeTab, hash: location.hash, layout: seats.dataset.layout || null,
    seatsHidden: seats.hidden, seatsDisplay: getComputedStyle(seats).display,
    seatsHeight: Math.round(seats.getBoundingClientRect().height),
    chosenTop: Math.round(chosen.getBoundingClientRect().top), barBottom: Math.round(bar.bottom),
    ghosts: document.querySelectorAll('.seat-map-ghost').length,
    shown: [...document.querySelectorAll('[data-tab-panel]')]
      .filter(p => getComputedStyle(p).display !== 'none').map(p => p.dataset.tabPanel),
  };
}"""


def main():
    failures = []
    errors = []

    def check(label, condition, detail=""):
        print(("PASS " if condition else "FAIL ") + label + (f" — {detail}" if detail and not condition else ""))
        if not condition:
            failures.append(label)

    seats = lattice(4, 13, 3.9, 6.5, 8.0, 0.3, seed=14)  # 52 Seats in a long room
    for name, viewport, want_layout in [
        ("narrow window", {"width": 760, "height": 900}, "stack"),
        ("short window", {"width": 1280, "height": 560}, "stack"),
        ("wide window", {"width": 1440, "height": 1000}, "side"),
    ]:
        with dashboard_page(room_fixture(29, 64, seats), viewport, errors) as page:
            page.wait_for_function("() => document.querySelectorAll('#spatial .element-dot').length === 52",
                                   timeout=15000)
            page.wait_for_function("() => !document.querySelector('#initial-loading') "
                                   "|| document.querySelector('#initial-loading').hidden", timeout=10000)
            layout = page.evaluate("document.querySelector('#tab-seats').dataset.layout")
            check(f"{name}: the Seats tab lays out as {want_layout}", layout == want_layout, repr(layout))
            for tab in OTHER_TABS:
                page.evaluate("location.hash = '#seats'")
                page.wait_for_function("() => activeTab === 'seats' && !document.querySelector('#tab-seats').hidden",
                                       timeout=5000)
                page.wait_for_timeout(100)
                box = page.locator(f'#primary-tabs [data-tab="{tab}"]').bounding_box()
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                page.wait_for_function("name => activeTab === name", arg=tab, timeout=5000)
                page.wait_for_timeout(50)
                facts = page.evaluate(PROBE, tab)
                check(f"{name}: clicking {tab} from Seats takes the Seats panel off the page",
                      facts["seatsDisplay"] == "none" and facts["seatsHeight"] == 0, repr(facts))
                check(f"{name}: after clicking {tab}, only the {tab} panel shows",
                      facts["shown"] == [tab], repr(facts["shown"]))
                check(f"{name}: the {tab} panel sits right under the tab bar",
                      abs(facts["chosenTop"] - facts["barBottom"]) <= 2, repr(facts))
                if SHOTS and tab == "devices":
                    page.screenshot(path=os.path.join(SHOTS, f"tab-switch-{want_layout}-{viewport['width']}.png"))

    check("no page errors", not errors, repr(errors))
    if failures:
        raise SystemExit(f"{len(failures)} tab switch check(s) failed")
    print("Seats tab switch checks passed")


if __name__ == "__main__":
    main()
