// The fold: a collapsible section built on <details>. Styles in css/fold.css.
//
// A pane that renders from a template string calls Fold.html() each time; the
// open state comes from what the operator last chose, so a re-render never
// resets a fold. Static markup needs only class="fold" and data-fold="<id>":
// Fold.init() applies the stored state on load.
//
//   Fold.html({ id, title, summary, fault, body, open, problem, warn, card, attrs })
//   Fold.isOpen(id, { open, problem })   the state html() would render
//   Fold.set(id, { summary, fault, problem, warn })   update a mounted fold in place
//   Fold.init(root)                       apply stored state to static folds
//
// State lives in localStorage under one key per fold: "bopos-fold:<id>" holds
// "1" (open) or "0" (closed). An id names a place, not a thing: use
// "device.audio", not one id per device, unless each should remember its own.
//
// A fold flagged `problem` opens itself and shows the warning mark. Closing it
// by hand holds until the problem clears; that choice isn't stored, so the
// next problem opens it again.
(function (root, factory) {
  const api = factory(root);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Fold = api;
})(typeof window !== "undefined" ? window : globalThis, function (root) {
  "use strict";

  const PREFIX = "bopos-fold:";
  // Problem folds the operator closed by hand, until their problem clears.
  const dismissed = new Set();

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function stored(id) {
    try {
      const value = root.localStorage.getItem(PREFIX + id);
      return value === "1" ? true : value === "0" ? false : null;
    } catch (_error) {
      return null;
    }
  }

  function store(id, open) {
    try {
      root.localStorage.setItem(PREFIX + id, open ? "1" : "0");
    } catch (_error) {
      // The fold still works for this page when storage is unavailable.
    }
  }

  function isOpen(id, options = {}) {
    if (options.problem) return !dismissed.has(id);
    dismissed.delete(id);
    const value = stored(id);
    return value === null ? Boolean(options.open) : value;
  }

  // `title` and `summary` are text and get escaped; `body` and `actions` are
  // markup the caller has already escaped.
  function summaryHtml(summary, fault) {
    return fault ? `<span class="fold-fault">${esc(fault)}</span>${summary ? ' · ' : ''}<span class="fold-fact">${esc(summary)}</span>` : esc(summary);
  }

  function html(options) {
    const { id, title, summary = "", fault = "", body = "", actions = "", problem = false, card = false, attrs = "" } = options;
    const warn = options.warn ?? problem;
    const open = isOpen(id, options);
    return (
      `<details class="fold${card ? " fold-card" : ""}" data-fold="${esc(id)}"${problem ? " data-fold-problem" : ""}${fault ? " data-fold-fault" : ""}${open ? " open" : ""}${attrs ? " " + attrs : ""}>` +
      `<summary class="fold-head">` +
      `<span class="fold-warn" role="img" aria-label="warning"${warn ? "" : " hidden"}>⚠</span>` +
      `<span class="fold-title">${esc(title)}</span>` +
      `<span class="fold-summary">${summaryHtml(summary, fault)}</span>` +
      (actions ? `<span class="fold-actions">${actions}</span>` : "") +
      `</summary><div class="fold-body">${body}</div></details>`
    );
  }

  function find(target) {
    if (typeof target !== "string") return target;
    return [...root.document.querySelectorAll("details.fold[data-fold]")].find((el) => el.dataset.fold === target) || null;
  }

  function set(target, options = {}) {
    const el = find(target);
    if (!el) return;
    const id = el.dataset.fold;
    if ("summary" in options || "fault" in options) {
      const slot = el.querySelector(":scope > .fold-head > .fold-summary");
      if (slot) {
        const fault = options.fault ?? slot.querySelector(".fold-fault")?.textContent ?? "";
        const summary = options.summary ?? slot.querySelector(".fold-fact")?.textContent ?? slot.textContent;
        const markup = summaryHtml(summary, fault);
        if (slot.innerHTML !== markup) slot.innerHTML = markup;
        el.toggleAttribute("data-fold-fault", Boolean(fault));
      }
    }
    if ("problem" in options) {
      const was = el.hasAttribute("data-fold-problem");
      el.toggleAttribute("data-fold-problem", Boolean(options.problem));
      if (Boolean(options.problem) !== was) el.open = isOpen(id, { problem: options.problem, open: el.open });
    }
    if ("warn" in options || "problem" in options) {
      const mark = el.querySelector(":scope > .fold-head > .fold-warn");
      if (mark) mark.hidden = !(options.warn ?? options.problem);
    }
  }

  function init(scope) {
    (scope || root.document).querySelectorAll("details.fold[data-fold]").forEach((el) => {
      el.open = isOpen(el.dataset.fold, { open: el.hasAttribute("open"), problem: el.hasAttribute("data-fold-problem") });
    });
  }

  if (root.document) {
    // Only a click on the header counts as the operator's choice (Enter and
    // Space on a focused summary arrive as clicks too). The `toggle` event
    // also fires for folds a render opened, which must not be stored.
    root.document.addEventListener("click", (event) => {
      const target = event.target instanceof root.Element ? event.target : null;
      const head = target && target.closest("summary.fold-head");
      if (!head) return;
      if (target.closest(".fold-actions")) {
        // A control in the header acts; it doesn't fold.
        if (!target.closest("a[href]")) event.preventDefault();
        return;
      }
      const el = head.parentElement;
      if (!el || !el.dataset.fold) return;
      const id = el.dataset.fold;
      root.setTimeout(() => {
        if (el.hasAttribute("data-fold-problem")) {
          if (el.open) dismissed.delete(id);
          else dismissed.add(id);
        } else store(id, el.open);
      }, 0);
    });
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => init());
    else init();
  }

  return { html, isOpen, set, init, PREFIX };
});
