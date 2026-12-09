#!/usr/bin/env python3
"""The shared primitives behave as the style sheet page shows them.

Runs against dashboard/static served as plain files (no dashboard process):
/styleguide.html loads the app's own stylesheets plus fold.js and tip.js.

Proves:
  * a fold toggles from the keyboard, and its state survives a reload under
    one localStorage key per fold;
  * a re-render through Fold.html() keeps what the operator chose;
  * a fold flagged as holding a problem opens itself, stays closed once the
    operator closes it, and that choice isn't stored;
  * a control in a fold's header acts without folding it;
  * a tooltip opens on keyboard focus and on hover, carries role=tooltip,
    closes on Escape, and its target carries a description for screen readers;
  * button labels render as written (no blanket capitalise), the selected tab
    is marked by an underline rather than a box, and the light ground is a
    neutral grey.

Owned by code surface: css/foundations.css, css/fold.css, css/tip.css,
js/fold.js, js/tip.js, styleguide.html and the shell rules in css/style.css.
"""

import functools
import http.server
import os
import sys
import threading

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
REPO = os.path.realpath(os.path.dirname(__file__))
while not os.path.isfile(os.path.join(REPO, "tools", "simfleet.py")):
    parent = os.path.dirname(REPO)
    if parent == REPO:
        raise SystemExit("cannot locate bopOS repository")
    REPO = parent
STATIC = os.path.join(REPO, "dashboard", "static")
FAILURES = []


def check(label, condition, detail=""):
    print("[{}] {}{}".format("PASS" if condition else "FAIL", label,
                             " -- " + str(detail) if detail and not condition else ""), flush=True)
    if not condition:
        FAILURES.append(label)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def fold_open(page, fold_id):
    return page.evaluate(
        "id => document.querySelector(`details[data-fold='${id}']`).open", fold_id)


def main():
    handler = functools.partial(Quiet, directory=STATIC)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:{}".format(server.server_address[1])
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/styleguide.html")
            page.evaluate("localStorage.setItem('bopos-theme','light')")
            page.reload()

            # ---- fold: keyboard, persistence -------------------------------
            params = "details[data-fold='styleguide.params']"
            check("a fold starts as its markup says", fold_open(page, "styleguide.params") is False)
            page.focus(params + " > summary")
            page.keyboard.press("Enter")
            page.wait_for_function("localStorage.getItem('bopos-fold:styleguide.params') === '1'")
            check("Enter on the header opens the fold", fold_open(page, "styleguide.params") is True)
            page.reload()
            check("open state survives a reload", fold_open(page, "styleguide.params") is True)
            page.click(params + " > summary .fold-title")
            page.wait_for_function("localStorage.getItem('bopos-fold:styleguide.params') === '0'")
            page.reload()
            check("closed state survives a reload", fold_open(page, "styleguide.params") is False)
            check("the summary stays visible on a closed fold",
                  page.locator(params + " .fold-summary").is_visible()
                  and not page.locator(params + " .fold-body").is_visible())

            # ---- fold: re-render keeps the operator's choice ----------------
            page.evaluate("""() => {
              const host = document.createElement('section'); host.id = 'rerender';
              document.querySelector('.sg-page').append(host);
              window.renderFold = (problem) => {
                host.innerHTML = Fold.html({id: 'verify.rerender', title: 'Re-rendered',
                  summary: problem ? 'broken' : 'fine', problem, body: '<p>body</p>'});
              };
              renderFold(false);
            }""")
            check("a rendered fold takes its default", fold_open(page, "verify.rerender") is False)
            page.click("#rerender summary .fold-title")
            page.wait_for_function("localStorage.getItem('bopos-fold:verify.rerender') === '1'")
            page.evaluate("renderFold(false)")
            check("a re-render keeps a fold the operator opened", fold_open(page, "verify.rerender") is True)
            page.click("#rerender summary .fold-title")
            page.wait_for_function("localStorage.getItem('bopos-fold:verify.rerender') === '0'")
            page.evaluate("renderFold(false)")
            check("a re-render keeps a fold the operator closed", fold_open(page, "verify.rerender") is False)

            # ---- fold: problems ---------------------------------------------
            page.evaluate("renderFold(true)")
            check("a problem opens the fold and shows the mark",
                  fold_open(page, "verify.rerender") is True
                  and page.locator("#rerender .fold-warn").is_visible())
            page.click("#rerender summary .fold-title")
            page.wait_for_function("!document.querySelector(\"details[data-fold='verify.rerender']\").open")
            page.wait_for_timeout(50)
            page.evaluate("renderFold(true)")
            check("a problem fold the operator closed stays closed across re-renders",
                  fold_open(page, "verify.rerender") is False)
            check("closing a problem fold isn't stored",
                  page.evaluate("localStorage.getItem('bopos-fold:verify.rerender')") == "0")
            page.evaluate("renderFold(false); renderFold(true)")
            check("the next problem opens it again", fold_open(page, "verify.rerender") is True)
            page.evaluate("Fold.set('verify.rerender', {summary: 'mended', problem: false})")
            check("Fold.set updates a mounted fold in place",
                  page.locator("#rerender .fold-summary").inner_text() == "mended"
                  and not page.locator("#rerender .fold-warn").is_visible()
                  and fold_open(page, "verify.rerender") is False)

            page.evaluate("Fold.set('verify.rerender', {fault:'Card missing', summary:'44100 Hz', problem:true})")
            check("a specific fault stays separate from the ordinary summary",
                  page.locator('#rerender .fold-fault').inner_text() == 'Card missing'
                  and page.locator('#rerender .fold-fact').inner_text() == '44100 Hz'
                  and page.evaluate("() => getComputedStyle(document.querySelector('#rerender .fold-fault')).color !== getComputedStyle(document.querySelector('#rerender .fold-fact')).color"))
            page.evaluate("Fold.set('verify.rerender', {summary:'48000 Hz'})")
            check("updating a fact preserves its fault phrase",
                  page.locator('#rerender .fold-fault').inner_text() == 'Card missing'
                  and page.locator('#rerender .fold-fact').inner_text() == '48000 Hz')
            page.evaluate("Fold.set('verify.rerender', {fault:'', problem:false})")
            check("clearing a fault retains the ordinary fact and hides its mark",
                  page.locator('#rerender .fold-summary').inner_text() == '48000 Hz'
                  and page.locator('#rerender .fold-fault').count() == 0
                  and not page.locator('#rerender .fold-warn').is_visible())

            # ---- fold: header controls --------------------------------------
            page.evaluate("""() => {
              window.headerClicks = 0;
              document.querySelector("details[data-fold='styleguide.report'] .fold-actions button")
                .addEventListener('click', () => window.headerClicks++);
            }""")
            before = fold_open(page, "styleguide.report")
            page.click("details[data-fold='styleguide.report'] .fold-actions button")
            check("a control in the header acts without folding",
                  page.evaluate("window.headerClicks") == 1
                  and fold_open(page, "styleguide.report") == before)

            # ---- fold: body shares an edge with its header content ------------
            # The rule fold.css states for a plain fold: the body is inset by
            # the marker and its gap, so it starts where the header's first
            # item (the warning mark, else the title) starts. A card fold is
            # the same fold, not an exception (ux-3 design review).
            edges = page.evaluate("""() => {
              const out = [];
              for (const d of document.querySelectorAll('details.fold[data-fold^="styleguide."]')) {
                d.open = true;
                const lead = [...d.querySelectorAll(':scope > .fold-head > .fold-warn, :scope > .fold-head > .fold-title')]
                  .find((el) => el.getClientRects().length);
                const body = d.querySelector(':scope > .fold-body');
                const edge = body.getBoundingClientRect().left + parseFloat(getComputedStyle(body).paddingLeft);
                out.push({id: d.dataset.fold, card: d.classList.contains('fold-card'),
                          lead: lead.getBoundingClientRect().left, body: edge});
              }
              return out;
            }""")
            check("the specimen page shows plain and card folds",
                  any(e["card"] for e in edges) and any(not e["card"] for e in edges), edges)
            bad = [e for e in edges if abs(e["lead"] - e["body"]) > 0.5]
            check("every fold body starts where its header content starts", not bad, bad)

            # ---- tooltip ----------------------------------------------------
            bubble = page.locator("#tip-bubble")
            page.focus(".sg-facts .dot")
            page.keyboard.press("Tab")
            page.keyboard.press("Shift+Tab")
            page.wait_for_function("document.querySelector('#tip-bubble') && !document.querySelector('#tip-bubble').hidden")
            check("keyboard focus opens the tooltip",
                  bubble.inner_text().startswith("Online") and bubble.get_attribute("role") == "tooltip")
            page.keyboard.press("Escape")
            check("Escape closes the tooltip", not bubble.is_visible())
            page.hover(".sg-facts .sg-pill")
            page.wait_for_function("!document.querySelector('#tip-bubble').hidden")
            check("hover opens the tooltip", "different patch" in bubble.inner_text())
            box = bubble.bounding_box()
            check("the bubble stays inside the viewport",
                  box and box["x"] >= 0 and box["x"] + box["width"] <= 1440 and box["y"] >= 0)
            page.mouse.move(5, 5)
            page.wait_for_function("document.querySelector('#tip-bubble').hidden")
            check("leaving closes the tooltip", True)
            # Live rosters can replace their DOM several times during the
            # hover delay. A new node must not restart that delay forever.
            page.evaluate("""() => {
              window.tipRefresh = setInterval(() => {
                const el = document.querySelector('.sg-facts .sg-pill');
                el.replaceWith(el.cloneNode(true));
              }, 100);
            }""")
            page.locator('.sg-facts .sg-pill').hover(force=True)
            page.wait_for_function("!document.querySelector('#tip-bubble').hidden", timeout=2500)
            check("hover opens while the target re-renders faster than the tooltip delay",
                  "different patch" in bubble.inner_text())
            page.wait_for_timeout(600)
            check("the tooltip follows replacement targets", bubble.is_visible())
            page.evaluate("clearInterval(window.tipRefresh)")
            page.mouse.move(5, 5)
            made = page.evaluate("""() => {
              const host = document.querySelector('#rerender');
              host.insertAdjacentHTML('beforeend', `<i id="made" ${Tip.attrs('A "quoted" <fact>', {label: 'Fact'})}>•</i>`);
              const el = document.querySelector('#made');
              return {tip: el.dataset.tip, described: el.getAttribute('aria-description'),
                      role: el.getAttribute('role'), label: el.getAttribute('aria-label'), tab: el.tabIndex};
            }""")
            check("Tip.attrs gives focus, a name and a description, escaped",
                  made == {"tip": 'A "quoted" <fact>', "described": 'A "quoted" <fact>',
                           "role": "img", "label": "Fact", "tab": 0}, made)
            attached = page.evaluate("""() => {
              const button = document.createElement('button'); button.title = 'old'; button.id = 'attached';
              document.querySelector('#rerender').append(button);
              Tip.attach(button, 'new');
              return [button.dataset.tip, button.hasAttribute('title'), button.hasAttribute('data-tip-target')];
            }""")
            check("Tip.attach replaces title and leaves a control's focus alone", attached == ["new", False, False], attached)

            # ---- shell and ranks --------------------------------------------
            styles = page.evaluate("""() => {
              const cs = (sel) => getComputedStyle(document.querySelector(sel));
              const tab = cs('.primary-tabs button[aria-selected="true"]');
              const idle = cs('.primary-tabs button[aria-selected="false"]');
              return {
                transform: cs('.btn-row button:not([class])').textTransform,
                tabBg: tab.backgroundColor, tabUnder: tab.borderBottomColor, tabTop: tab.borderTopWidth,
                idleUnder: idle.borderBottomColor, accent: cs('.btn-primary').backgroundColor,
                ground: getComputedStyle(document.body).backgroundColor,
                perfBorder: cs('#performance-toggle').borderTopColor,
                amber: (() => { const i = document.createElement('i'); i.style.color = 'var(--amber)';
                                document.body.append(i); const c = getComputedStyle(i).color; i.remove(); return c; })(),
                quietBorder: cs('.btn-quiet').borderTopColor, quietBg: cs('.btn-quiet').backgroundColor,
              };
            }""")
            check("button labels render as written", styles["transform"] == "none", styles["transform"])
            check("the selected tab is underlined in the accent, not boxed",
                  styles["tabUnder"] == styles["accent"] and styles["tabTop"] == "0px"
                  and styles["tabBg"] == "rgba(0, 0, 0, 0)" and styles["idleUnder"] != styles["accent"], styles)
            check("the Performance switch has no amber outline at rest",
                  styles["perfBorder"] != styles["amber"], styles)
            check("a quiet button draws no box",
                  styles["quietBg"] == "rgba(0, 0, 0, 0)" and styles["quietBorder"] == "rgba(0, 0, 0, 0)", styles)
            r, g, b = [int(part) for part in styles["ground"][4:-1].split(",")[:3]]
            check("the light ground is a neutral cool grey",
                  max(r, g, b) - min(r, g, b) <= 12 and b >= r, styles["ground"])
            check("no page errors", not errors, errors)
            browser.close()
    finally:
        server.shutdown()
    if FAILURES:
        print("\n{} check(s) failed".format(len(FAILURES)))
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
