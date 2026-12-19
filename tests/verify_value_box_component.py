#!/usr/bin/env python3
"""Focused browser checks for the shared numeric value-box component."""

import os
import sys

from playwright.sync_api import sync_playwright

sys.dont_write_bytecode = True
HERE = os.path.realpath(os.path.dirname(__file__))
REPO = HERE
while not os.path.isfile(os.path.join(REPO, "dashboard", "static", "js", "value-box.js")):
    parent = os.path.dirname(REPO)
    if parent == REPO:
        raise SystemExit("cannot locate bopOS repository")
    REPO = parent

FAILURES = []


def check(label, condition, detail=""):
    print("[{}] {}{}".format(
        "PASS" if condition else "FAIL", label,
        " -- " + detail if detail and not condition else ""))
    if not condition:
        FAILURES.append(label)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content("""
      <style>
        :root {
          --row-h:24px; --input:#10161b; --control-line:#74818c;
          --radius-small:3px; --text:#e8edf1;
        }
      </style>
      <input id="float" type="number" min="0" max="10" step="any" value="1">
      <input id="integer" type="number" min="0" max="10" step="1" value="2">
      <output id="precise">3</output>
      <!-- 05b: the drawer's arg boxes used to carry spinner suppression in
           control-panel.css. That rule is gone; the component must cover them. -->
      <div class="live-card"><input id="drawer" class="live-gen-num"
        type="number" min="0" max="10" step="any" value="4"></div>
    """)
    page.add_style_tag(path=os.path.join(
        REPO, "dashboard", "static", "css", "control-panel.css"))
    page.add_style_tag(path=os.path.join(
        REPO, "dashboard", "static", "css", "value-box.css"))
    page.add_script_tag(path=os.path.join(
        REPO, "dashboard", "static", "js", "value-box.js"))
    page.add_script_tag(path=os.path.join(
        REPO, "dashboard", "static", "js", "precision-field.js"))

    page.wait_for_function(
        "document.querySelectorAll('input.value-box').length === 3")
    float_box = page.locator("#float")
    integer_box = page.locator("#integer")
    check("native number fields adopt the component",
          float_box.evaluate("el => el.classList.contains('value-box')"))
    check("standard width is 58px",
          float_box.evaluate("el => getComputedStyle(el).width") == "58px")
    check("float boxes align left",
          float_box.evaluate("el => getComputedStyle(el).textAlign") == "left")
    check("integer boxes align right",
          integer_box.evaluate("el => getComputedStyle(el).textAlign") == "right")

    page.evaluate("""
      window.seen = null;
      window.inputSeen = null;
      document.querySelector('#float').onchange = event => {
        window.seen = event.target.value;
      };
      document.querySelector('#float').oninput = event => {
        window.inputSeen = event.target.value;
      };
      void 0;
    """)
    float_box.fill("1.23456789")
    float_box.press("Enter")
    check("float commits round to six significant figures",
          page.evaluate("window.seen") == "1.23457",
          str(page.evaluate("window.seen")))
    check("normalized commits update input-backed drafts",
          page.evaluate("window.inputSeen") == "1.23457",
          str(page.evaluate("window.inputSeen")))
    integer_box.fill("6.7")
    integer_box.press("Enter")
    check("integer commits round to whole values", integer_box.input_value() == "7")
    float_box.fill("99")
    float_box.press("Enter")
    check("commits clamp to declared bounds", float_box.input_value() == "10")

    page.evaluate("""
      const field = document.createElement('input');
      field.id = 'dynamic';
      field.type = 'number';
      field.step = 'any';
      document.body.append(field);
      void 0;
    """)
    page.wait_for_function(
        "document.querySelector('#dynamic').classList.contains('value-box')")
    check("dynamically rendered fields adopt the component",
          page.locator("#dynamic").evaluate(
              "el => getComputedStyle(el).width") == "58px")

    page.evaluate("""
      window.preciseCommit = null;
      PrecisionField.attach(document.querySelector('#precise'), {
        min: 0, max: 5, integer: false, value: 3, label: 'precision'
      }, value => { window.preciseCommit = value; });
      void 0;
    """)
    precise = page.locator("#precise")
    check("precision readouts use the same 58px face",
          precise.evaluate("el => getComputedStyle(el).width") == "58px")
    precise.click()
    editor = page.locator("input.precise-input")
    check("precision editor keeps value-box geometry",
          editor.evaluate("el => getComputedStyle(el).width") == "58px")
    editor.fill("7.123456")
    editor.press("Enter")
    check("precision commits share clamping",
          page.evaluate("window.preciseCommit") == 5)

    # 05b: one face, one appearance. Native inc/dec arrows showed on every
    # numeric entry except the generator drawer's, which suppressed them with a
    # surface-scoped rule of its own.
    # `getComputedStyle(el, '::-webkit-inner-spin-button')` cannot answer this:
    # Chromium mirrors the host element's own values onto that pseudo (it
    # reports the input's width, not a spinner box), and headless does not
    # paint the spinner at all, so a screenshot probe would pass vacuously
    # Assert the mechanism that removes the buttons.
    face = "el => getComputedStyle(el).webkitAppearance"
    check("value boxes carry the spinner-free textfield face",
          float_box.evaluate(face) == "textfield", str(float_box.evaluate(face)))
    check("drawer arg boxes inherit the face from the component",
          page.locator("#drawer").evaluate(face) == "textfield",
          str(page.locator("#drawer").evaluate(face)))
    check("dynamically rendered fields inherit the face too",
          page.locator("#dynamic").evaluate(face) == "textfield",
          str(page.locator("#dynamic").evaluate(face)))

    # Removing the buttons must not remove the behavior: the arrows are gone,
    # the keyboard step is not. Event lead steps 50, so step is read from the
    # declaration rather than assumed to be 1.
    integer_box.fill("2")
    integer_box.press("ArrowUp")
    check("keyboard up still steps an integer box",
          integer_box.input_value() == "3", integer_box.input_value())
    integer_box.press("ArrowDown")
    integer_box.press("ArrowDown")
    check("keyboard down still steps an integer box",
          integer_box.input_value() == "1", integer_box.input_value())

    # ux-6b bug 5: the 58px box used to cut long numbers off at its edge.
    # `overflow` is the measured text against the room inside the box, so a
    # cut-off digit shows up as a positive number whatever the font did.
    OVERFLOW = """el => {
      const style = getComputedStyle(el);
      const room = parseFloat(style.width) - parseFloat(style.paddingLeft)
        - parseFloat(style.paddingRight) - parseFloat(style.borderLeftWidth)
        - parseFloat(style.borderRightWidth);
      const text = el.tagName === "OUTPUT" ? el.textContent : el.value;
      const ruler = document.createElement("span");
      ruler.style.cssText = "position:absolute;visibility:hidden;white-space:pre;"
        + `font-family:${style.fontFamily};font-size:${style.fontSize};`
        + `font-weight:${style.fontWeight};letter-spacing:${style.letterSpacing};`
        + "font-variant-numeric:tabular-nums";
      ruler.textContent = text;
      document.body.appendChild(ruler);
      const width = ruler.getBoundingClientRect().width;
      ruler.remove();
      return {text, width, room, over: width - room, size: style.fontSize,
              scroll: el.scrollWidth - el.clientWidth};
    }"""
    typed = page.locator("#float")
    for text in ("0.123456", "-0.123456", "12345.6", "123456", "-1234567"):
        typed.fill(text)
        typed.dispatch_event("change")
        measured = typed.evaluate(OVERFLOW)
        check("a typed {} fits the box".format(text), measured["over"] <= 0.5,
              repr(measured))
    page.evaluate("""() => {
      const out = document.createElement("output");
      out.id = "readout"; out.className = "value-box";
      document.body.appendChild(out);
    }""")
    readout = page.locator("#readout")
    for text, shown in (("0.700618", None), ("12345.7", None), ("-0.700618", None),
                        ("0.0000123456", "1.23456e-5")):
        readout.evaluate("(el, t) => { el.value = t; }", text)
        page.wait_for_timeout(50)
        measured = readout.evaluate(OVERFLOW)
        check("a readout of {} fits the box".format(text),
              measured["over"] <= 0.5, repr(measured))
        if shown:
            check("a number too long even when small is abbreviated, not cut",
                  measured["text"] == shown, repr(measured))
    readout.evaluate("el => { el.value = '0.5'; }")
    page.wait_for_timeout(50)
    check("a short number returns to the normal size",
          readout.evaluate("el => getComputedStyle(el).fontSize") == "12px")
    # A fade rewrites its readout every frame. Same-shaped values (same length,
    # same "." placement; digits are tabular) must not be re-measured.
    readout.evaluate("el => { el.value = '0.123456'; }")
    page.wait_for_timeout(50)
    page.evaluate("""() => {
      window.__styleReads = 0;
      const real = window.getComputedStyle.bind(window);
      window.getComputedStyle = (...args) => { window.__styleReads++; return real(...args); };
    }""")
    for step in range(20):
        readout.evaluate("(el, n) => { el.value = '0.' + String(100000 + n * 7); }", step)
        page.wait_for_timeout(5)
    page.wait_for_timeout(50)
    reads = page.evaluate("() => window.__styleReads")
    check("same-shaped writes are not re-measured", reads == 0, "{} style reads".format(reads))
    readout.evaluate("el => { el.value = '-0.700618'; }")
    page.wait_for_timeout(50)
    # An abbreviated readout is not cached by shape: a fade over a large
    # parameter writes a new too-long value of the same shape every frame.
    abbreviated = []
    for text in ("0.0000123456", "0.0000123457", "0.0000987654"):
        readout.evaluate("(el, t) => { el.value = t; }", text)
        page.wait_for_timeout(50)
        measured = readout.evaluate(OVERFLOW)
        abbreviated.append((measured["text"], round(measured["over"], 1)))
    check("consecutive same-shape too-long writes each end abbreviated and fit",
          abbreviated == [("1.23456e-5", abbreviated[0][1]),
                          ("1.23457e-5", abbreviated[1][1]),
                          ("9.87654e-5", abbreviated[2][1])]
          and all(over <= 0.5 for _text, over in abbreviated), repr(abbreviated))
    readout.evaluate("el => { el.value = '-0.700618'; }")
    page.wait_for_timeout(50)
    check("a longer shape is measured and fits",
          readout.evaluate(OVERFLOW)["over"] <= 0.5)
    check("format rounds to the wire's six figures",
          page.evaluate("() => [ValueBox.format(12345.678, false),"
                        " ValueBox.format(0.7006184, false),"
                        " ValueBox.format(2.6, true), ValueBox.format('', false)]")
          == ["12345.7", "0.700618", "3", ""])
    browser.close()

# The same boxes inside real control-card markup: a declared default of
# 12345.678 and the value a stopped generator leaves. The server already
# rounds that value to the wire's six figures (`canonical_float`), so what
# remains is whether the card can show it.
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.route("https://boxes.test/**", lambda route: route.fulfill(
        status=200, content_type="text/html",
        body='<div id="root" class="live-card"></div>'))
    page.goto("https://boxes.test/")
    for sheet in ("style.css", "control-panel.css", "value-box.css"):
        path = os.path.join(REPO, "dashboard", "static", "css", sheet)
        if os.path.isfile(path):
            page.add_style_tag(path=path)
    for script in ("osc-message.js", "paramspec.js", "param-generator.js",
                   "value-box.js", "precision-field.js", "control-surface.js"):
        page.add_script_tag(path=os.path.join(
            REPO, "dashboard", "static", "js", script))
    page.evaluate("""() => {
      const declarations = [
        {identity: "big", name: "big", kind: "float", min: 0, max: 20000, default: 12345.678},
        {identity: "density", name: "density", kind: "float", min: 0, max: 1, default: 0.5},
        {identity: "count", name: "count", kind: "int", min: 0, max: 99999999, default: 1234567},
        // Long enough that no font fits it at the smallest size: 8 digits
        // fit at 9px on the Linux runner's fonts (CI, 2026-12-19).
        {identity: "huge", name: "huge", kind: "int", min: 0, max: 9999999999999, default: 1234567890123},
      ];
      const seat = {id: 0, bound: "u0", params: {density: 0.7006184, big: 12345.678}};
      window.installation = {seats: {0: seat}, live_controls: {declarations}};
      const surface = ControlSurface.create({
        getState: () => installation, send: () => {}, setInteracting: () => {},
        deviceForSeat: () => ({online: true, engine_alive: 1}),
      });
      const root = document.querySelector("#root");
      root.innerHTML = surface.tree("seat", 0, [seat],
        declarations.map(d => ({...d, path: []})), false);
      surface.bind(root);
    }""")
    page.wait_for_selector("#root output.live-param-value")
    page.wait_for_timeout(100)
    rows = page.evaluate("""() => [...document.querySelectorAll("#root output.live-param-value")]
      .map(el => {
        const style = getComputedStyle(el);
        const room = parseFloat(style.width) - parseFloat(style.paddingLeft)
          - parseFloat(style.paddingRight) - 2;
        const ruler = document.createElement("span");
        ruler.style.cssText = "position:absolute;visibility:hidden;white-space:pre;"
          + `font-family:${style.fontFamily};font-size:${style.fontSize};`
          + `font-weight:${style.fontWeight};letter-spacing:${style.letterSpacing};`
          + "font-variant-numeric:tabular-nums";
        ruler.textContent = el.textContent;
        document.body.appendChild(ruler);
        const width = ruler.getBoundingClientRect().width;
        ruler.remove();
        return {name: el.getAttribute("aria-label"), text: el.textContent,
                over: width - room, size: style.fontSize,
                clipped: el.scrollWidth > el.clientWidth};
      })""")
    shot = os.environ.get("VALUE_BOX_SHOT")
    if shot:
        page.locator("#root").screenshot(path=shot)
    by_name = {row["name"]: row for row in rows}
    check("the card shows every value box", len(rows) == 4, repr(rows))
    check("a large default is rounded to the wire's figures and fits",
          by_name["big value"]["text"] == "12345.7"
          and by_name["big value"]["over"] <= 0.5, repr(by_name.get("big value")))
    check("a stopped generator's value reads whole and fits",
          by_name["density value"]["text"] == "0.700618"
          and by_name["density value"]["over"] <= 0.5,
          repr(by_name.get("density value")))
    check("a long integer fits",
          by_name["count value"]["text"] == "1234567"
          and by_name["count value"]["over"] <= 0.5,
          repr(by_name.get("count value")))
    check("a number too long to fit even at the smallest size is abbreviated",
          by_name["huge value"]["over"] <= 0.5
          and by_name["huge value"]["text"] != "1234567890123",
          repr(by_name.get("huge value")))
    check("no card box is clipped by its own edge",
          not any(row["clipped"] for row in rows), repr(rows))
    browser.close()

# The WebKit pseudo-element rule is the other half of the suppression and no
# DOM assertion can observe it, so pin where it lives: on the component, and
# not re-scoped onto any single surface.
def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as handle:
        return handle.read()


component = read("dashboard", "static", "css", "value-box.css")
panel = read("dashboard", "static", "css", "control-panel.css")
check("the component owns the webkit spinner rule",
      'input[type="number"]::-webkit-inner-spin-button' in component
      and 'input[type="number"]::-webkit-outer-spin-button' in component)
check("no surface re-scopes spinner suppression",
      "spin-button" not in panel
      and "appearance:textfield" not in panel.replace(" ", ""))

print("{} failures".format(len(FAILURES)))
raise SystemExit(1 if FAILURES else 0)
