// Tooltips that work from the keyboard and on touch. Styles in css/tip.css.
//
// `title` shows only under a resting mouse. This shows the same text on
// hover, on keyboard focus and on a tap, and gives it to screen readers.
//
// In a template string:
//   `<span class="dot online" ${Tip.attrs("Online: heard from in the last 3 s")}></span>`
//   `<button ${Tip.attrs("Flash this device's light", { control: true })}>Identify</button>`
// On an element:
//   Tip.attach(element, "text")      Tip.detach(element)
// By hand: data-tip="text" on anything focusable.
//
// Tip.attrs() writes data-tip and aria-description. For something that isn't
// a control it adds tabindex="0" and data-tip-target, so the keyboard can
// reach it; pass { control: true } for buttons, links and inputs, which
// already take focus. Give a bare glyph or dot a name as well: pass
// { label: "Online" } and it becomes role="img" with that aria-label.
//
// Pass { instant: true } to show it under the mouse at once, without the
// usual delay (a map chip whose whole job is to say who it is).
// Don't set `title` on the same element: the browser would show both.
// Text is plain; "\n" breaks a line. Escape closes the bubble.
(function () {
  "use strict";

  const SHOW_DELAY = 350;
  const TOUCH_HOLD = 4000;
  let bubble = null;
  let current = null;
  let timer = null;
  let pointer = null;
  let pending = null;

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function attrs(text, options = {}) {
    const safe = esc(text);
    let out = `data-tip="${safe}" aria-description="${safe}"`;
    if (options.label) out += ` role="img" aria-label="${esc(options.label)}"`;
    if (!options.control) out += ` tabindex="0" data-tip-target`;
    return out;
  }

  function attach(element, text, options = {}) {
    if (!element) return;
    element.dataset.tip = text;
    element.setAttribute("aria-description", text);
    if (element.hasAttribute("title")) element.removeAttribute("title");
    element.toggleAttribute("data-tip-instant", !!options.instant);
    if (options.label) {
      element.setAttribute("role", "img");
      element.setAttribute("aria-label", options.label);
    }
    const focusable = element.matches("a[href],button,input,select,textarea,summary,[tabindex]");
    if (!options.control && !focusable) {
      element.tabIndex = 0;
      element.setAttribute("data-tip-target", "");
    }
    if (current === element) show(element);
  }

  function detach(element) {
    if (!element) return;
    if (current === element) hide();
    delete element.dataset.tip;
    element.removeAttribute("aria-description");
  }

  function ensureBubble() {
    if (bubble && bubble.isConnected) return bubble;
    bubble = document.createElement("div");
    bubble.id = "tip-bubble";
    bubble.className = "tip-bubble";
    bubble.setAttribute("role", "tooltip");
    bubble.hidden = true;
    document.body.appendChild(bubble);
    return bubble;
  }

  function place(target) {
    const box = target.getBoundingClientRect();
    const size = bubble.getBoundingClientRect();
    const gap = 8;
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    let top = box.bottom + gap;
    if (top + size.height > height - gap && box.top - gap - size.height >= gap) top = box.top - gap - size.height;
    let left = box.left + box.width / 2 - size.width / 2;
    left = Math.max(gap, Math.min(left, width - size.width - gap));
    bubble.style.transform = `translate(${Math.round(left)}px, ${Math.round(top)}px)`;
  }

  function show(target) {
    const text = target.dataset.tip;
    if (!text) return;
    clearTimeout(timer);
    pending = null;
    ensureBubble();
    current = target;
    bubble.textContent = text;
    bubble.hidden = false;
    place(target);
  }

  function hide() {
    clearTimeout(timer);
    pending = null;
    current = null;
    if (bubble) bubble.hidden = true;
  }

  function tipTarget(node) {
    return node instanceof Element ? node.closest("[data-tip]") : null;
  }

  document.addEventListener("pointerover", (event) => {
    if (event.pointerType === "touch") return;
    pointer = [event.clientX, event.clientY];
    const target = tipTarget(event.target);
    if (!target || target === current) return;
    // A live row may be replaced faster than SHOW_DELAY. Keep the original
    // hover deadline and resolve its replacement when the timer fires.
    if (pending && !pending.isConnected) return;
    if ((current && !current.isConnected) || target.hasAttribute("data-tip-instant")) { show(target); return; }
    clearTimeout(timer);
    pending = target;
    timer = setTimeout(() => {
      pending = null;
      const next = pointer && tipTarget(document.elementFromPoint(pointer[0], pointer[1]));
      if (next) show(next);
    }, SHOW_DELAY);
  });
  document.addEventListener("pointermove", (event) => (pointer = [event.clientX, event.clientY]), { passive: true });
  document.addEventListener("pointerout", (event) => {
    if (event.pointerType === "touch") return;
    const target = tipTarget(event.target);
    if (!target || target.contains(event.relatedTarget)) return;
    if (!target.isConnected) return;
    if (document.activeElement === target && target.matches(":focus-visible")) return;
    hide();
  });
  document.addEventListener("focusin", (event) => {
    const target = tipTarget(event.target);
    // A mouse click focuses a button too; only keyboard focus should open it.
    if (target && target === event.target && target.matches(":focus-visible")) show(target);
  });
  document.addEventListener("focusout", (event) => {
    if (tipTarget(event.target) === current) hide();
  });
  document.addEventListener(
    "pointerdown",
    (event) => {
      const target = tipTarget(event.target);
      if (event.pointerType !== "touch") {
        // A press means the operator is acting, not reading.
        hide();
        return;
      }
      if (!target || target === current) {
        hide();
        return;
      }
      show(target);
      timer = setTimeout(hide, TOUCH_HOLD);
    },
    true,
  );
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && current) hide();
  });
  document.addEventListener("scroll", () => (current || pending) && hide(), true);
  // Panes re-render under the pointer: drop a bubble whose target has gone,
  // and follow one whose text changed.
  setInterval(() => {
    if (!current) return;
    if (!current.isConnected) {
      // The pane re-rendered: carry on with whatever replaced the target.
      const next = pointer && tipTarget(document.elementFromPoint(pointer[0], pointer[1]));
      if (next) show(next);
      else hide();
    } else if (!current.dataset.tip) hide();
    else if (bubble.textContent !== current.dataset.tip) show(current);
  }, 500);

  window.Tip = { attrs, attach, detach, show, hide };
})();
