(function () {
  "use strict";

  // The app-wide numeric-entry primitive. Native number inputs keep their
  // existing handlers and accessibility, while this layer gives them one face
  // and makes the value observed by those handlers safe for the PD float wire.
  function round(value, integer) {
    if (integer) return Math.round(value);
    return Number(value.toPrecision(6));
  }

  // What the box shows for a number: the same rounding the wire applies, so the
  // face never implies more digits than the device receives (a declared default
  // of 12345.678 reaches Pd as 12345.7). Anything that is not a finite number
  // passes through as written.
  function format(value, integer) {
    const number = typeof value === "number" ? value : Number(value);
    if (value === "" || value == null || !Number.isFinite(number)) return String(value ?? "");
    return String(round(number, integer));
  }

  // --- fitting -------------------------------------------------------------
  // The box is a fixed 58px slot (design: one width everywhere), so a long
  // number first shrinks, down to FIT_SIZES' floor, and only a number too long
  // even then is abbreviated. Typed text in an <input> is never rewritten
  // mid-edit; it only shrinks. A box cut off by its own edge shows a number
  // that is not the number (ux-6b bug 5).
  const FIT_SIZES = [12, 11, 10, 9];
  const written = new WeakMap();   // output -> the abbreviation we last wrote
  // element -> the text shape it last fitted at. Digits are tabular (every
  // digit the same width), so only the length and the placement of "." and "-"
  // change the width. A fade rewrites its readout every animation frame; a
  // value that keeps its shape costs a regex and nothing else.
  const fitted = new WeakMap();
  const shapeOf = text => String(text).replace(/\d/g, "0");
  let ruler = null;

  function measure(element, text, size) {
    if (!ruler) {
      ruler = document.createElement("span");
      ruler.setAttribute("aria-hidden", "true");
      ruler.style.cssText = "position:absolute;left:-9999px;top:0;visibility:hidden;white-space:pre";
    }
    if (!ruler.isConnected) document.body.appendChild(ruler);
    const style = getComputedStyle(element);
    ruler.style.fontFamily = style.fontFamily;
    ruler.style.fontWeight = style.fontWeight;
    ruler.style.fontVariantNumeric = style.fontVariantNumeric;
    ruler.style.letterSpacing = style.letterSpacing;
    ruler.style.fontSize = `${size}px`;
    ruler.textContent = text;
    return ruler.getBoundingClientRect().width;
  }

  function room(element) {
    const style = getComputedStyle(element);
    const width = parseFloat(style.width);
    if (!Number.isFinite(width)) return null;
    const edge = style.boxSizing === "border-box"
      ? parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
        + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth)
      : 0;
    return width - edge;
  }

  // Fewer and fewer significant figures, in exponent form once the plain
  // spelling cannot fit; the first spelling that fits at the smallest size.
  function abbreviate(element, number, size, available) {
    for (let digits = 6; digits >= 1; digits--) {
      const plain = String(Number(number.toPrecision(digits)));
      if (measure(element, plain, size) <= available) return plain;
      const exponent = Number(number.toPrecision(digits)).toExponential(Math.max(0, digits - 1))
        .replace("e+", "e");
      if (measure(element, exponent, size) <= available) return exponent;
    }
    return null;
  }

  function fit(element, force = false) {
    if (!element) return;
    if (force) fitted.delete(element);
    const isOutput = element.tagName === "OUTPUT";
    let text = isOutput ? element.textContent : element.value;
    if (isOutput) {
      if (written.has(element) && written.get(element) === text) text = element.dataset.full;
      else { written.delete(element); delete element.dataset.full; }
    }
    if (text == null) return;
    const shape = shapeOf(text);
    if (fitted.get(element) === shape) return;
    const available = room(element);
    if (available == null || available <= 0) return;
    let chosen = null;
    let abbreviated = false;
    for (const size of FIT_SIZES) {
      if (measure(element, text, size) <= available) { chosen = size; break; }
    }
    if (chosen == null) {
      chosen = FIT_SIZES[FIT_SIZES.length - 1];
      const number = Number(text);
      if (isOutput && text.trim() !== "" && Number.isFinite(number)) {
        const short = abbreviate(element, number, chosen, available);
        // Rewriting the same abbreviation would re-trigger the observer that
        // called us, so only write when the spelling actually changes.
        abbreviated = short != null && short !== text;
        if (short != null && short !== text && element.textContent !== short) {
          element.dataset.full = text;
          written.set(element, short);
          element.textContent = short;
        }
      }
    }
    if (chosen === FIT_SIZES[0]) element.style.removeProperty("font-size");
    else element.style.fontSize = `${chosen}px`;
    // Remember the shape only when the text fit as written. An abbreviated
    // readout must be measured again on every write: the next value of the
    // same shape is just as long and needs abbreviating itself.
    if (abbreviated) fitted.delete(element);
    else fitted.set(element, shape);
  }

  function integerSpec(element, spec = {}) {
    if (spec.integer != null) return Boolean(spec.integer);
    if (element.dataset.integer != null) return element.dataset.integer !== "false";
    return element.step === "1";
  }

  function decorate(element, spec = {}) {
    if (!element) return element;
    element.classList.add("value-box");
    if (integerSpec(element, spec)) element.dataset.integer = "true";
    else delete element.dataset.integer;
    fit(element, true);
    return element;
  }

  function normalize(input, spec = {}) {
    if (!input || input.value.trim() === "") return null;
    const previous = input.value;
    let value = Number(input.value);
    if (!Number.isFinite(value)) return null;
    const min = spec.min != null ? Number(spec.min)
      : input.min === "" ? null : Number(input.min);
    const max = spec.max != null ? Number(spec.max)
      : input.max === "" ? null : Number(input.max);
    if (min != null && Number.isFinite(min)) value = Math.max(min, value);
    if (max != null && Number.isFinite(max)) value = Math.min(max, value);
    value = round(value, integerSpec(input, spec));
    input.value = String(value);
    fit(input);
    // Draft editors commonly mirror native `input` events into an in-memory
    // model. Re-emit only when normalization changed the spelling so that
    // model receives the same safe value later read by `change` handlers.
    if (input.value !== previous) {
      input.dispatchEvent(new Event("input", {bubbles: true}));
    }
    return value;
  }

  function decorateTree(root) {
    if (root?.matches?.('input[type="number"]')) decorate(root);
    root?.querySelectorAll?.('input[type="number"]').forEach(input => decorate(input));
    if (root?.matches?.("output.value-box")) fit(root);
    root?.querySelectorAll?.("output.value-box").forEach(output => fit(output));
  }

  // Typing grows or shrinks the text; programmatic writes to an <output> show
  // up as child/text mutations. (A script writing `input.value` directly fires
  // nothing; the next render, change or normalize fits it.)
  document.addEventListener("input", event => {
    const input = event.target;
    if (input?.matches?.('input[type="number"].value-box')) fit(input);
  }, true);

  // Capture runs before the call sites' existing `onchange` handlers, so they
  // read the clamped/rounded value without becoming coupled to this component.
  document.addEventListener("change", event => {
    const input = event.target;
    if (input?.matches?.('input[type="number"]')) normalize(input);
  }, true);

  const start = () => {
    decorateTree(document);
    new MutationObserver(records => records.forEach(record => {
      record.addedNodes.forEach(node => {
        if (node.nodeType === Node.ELEMENT_NODE) decorateTree(node);
        else if (node.nodeType === Node.TEXT_NODE) {
          const owner = node.parentElement;
          if (owner?.matches?.("output.value-box")) fit(owner);
        }
      });
      if (record.type === "characterData") {
        const owner = record.target.parentElement;
        if (owner?.matches?.("output.value-box")) fit(owner);
      }
    })).observe(document.documentElement,
      {childList: true, subtree: true, characterData: true});
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, {once: true});
  } else start();

  window.ValueBox = Object.freeze({decorate, normalize, round, format, fit});
}());
