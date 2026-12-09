(function () {
  const STORAGE_KEY = "bopos.monitor.v1";
  const MONITOR_TABS = ["out", "in", "send", "reports", "system", "modules"];
  const CONSOLE_LIMIT = 500;
  const CONSOLE_VISIBLE = 200;
  const TRANSPORT_ERROR_LIMIT = 50;
  const SUPERVISOR_ERROR_LIMIT = 20;
  const DEFAULT_HEIGHT = 320;
  const MIN_HEIGHT = 180;

  function loadLayout() {
    try {
      const value = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
      const right = Array.isArray(value.panes?.right)
        ? value.panes.right.filter(kind => MONITOR_TABS.includes(kind)) : [];
      const left = Array.isArray(value.panes?.left)
        ? value.panes.left.filter(kind => MONITOR_TABS.includes(kind)
          && !right.includes(kind)) : [];
      for (const kind of MONITOR_TABS) {
        if (!left.includes(kind) && !right.includes(kind)) left.push(kind);
      }
      return {
        collapsed: typeof value.collapsed === "boolean" ? value.collapsed : true,
        active: MONITOR_TABS.includes(value.active) ? value.active : "out",
        height: Number.isFinite(value.height) ? value.height : DEFAULT_HEIGHT,
        panes: {left: left.length ? left : [...right], right: left.length ? right : []},
        activeByPane: {
          left: left.includes(value.activeByPane?.left) ? value.activeByPane.left : left[0],
          right: right.includes(value.activeByPane?.right) ? value.activeByPane.right : right[0],
        },
        splitRatio: Number.isFinite(value.splitRatio)
          ? Math.max(30, Math.min(70, value.splitRatio)) : 50,
      };
    } catch (_error) {
      return {
        collapsed: true, active: "out", height: DEFAULT_HEIGHT,
        panes: {left: [...MONITOR_TABS], right: []},
        activeByPane: {left: "out", right: null}, splitRatio: 50,
      };
    }
  }

  const layout = loadLayout();
  const monitor = document.createElement("div");
  monitor.id = "monitor-dock";
  monitor.classList.toggle("is-collapsed", layout.collapsed);
  monitor.innerHTML = `
    <div class="monitor-resize" role="separator" aria-orientation="horizontal"
         aria-label="Resize Monitor" tabindex="0"></div>
    <div class="monitor-header">
      <strong class="monitor-title">Monitor</strong>
      <div class="monitor-tabs" role="tablist" aria-label="Monitor views">
        <button type="button" role="tab" data-monitor-tab="out"
                aria-controls="monitor-panel-out">Outgoing</button>
        <button type="button" role="tab" data-monitor-tab="in"
                aria-controls="monitor-panel-in">Incoming</button>
        <button type="button" role="tab" data-monitor-tab="send"
                aria-controls="monitor-panel-send">Send</button>
        <button type="button" role="tab" data-monitor-tab="reports"
                aria-controls="monitor-panel-reports">Reports</button>
        <button type="button" role="tab" data-monitor-tab="system"
                aria-controls="monitor-panel-system">System</button>
        <button type="button" role="tab" data-monitor-tab="modules"
                aria-controls="monitor-panel-modules">Modules</button>
      </div>
      <button type="button" class="monitor-popout" data-monitor-popout>Pop-out</button>
      <button type="button" class="monitor-collapse" data-monitor-collapse
              aria-label="Expand Monitor"></button>
    </div>
    <div class="monitor-body">
      <div id="monitor-panel-modules" class="monitor-panel" role="tabpanel"
           data-monitor-panel="modules"></div>
      ${["out", "in"].map(kind => `
        <div id="monitor-panel-${kind}" class="monitor-panel" role="tabpanel"
             data-monitor-panel="${kind}" data-console="${kind}">
          <div class="monitor-console-bar">
            <input data-console-filter type="text" autocomplete="off" spellcheck="false"
                   placeholder="Search retained lines: /p/* !/sync"
                   aria-label="${kind === "out" ? "Outgoing" : "Incoming"} retained lines search">
            ${kind === "in" ? `<div class="monitor-source" role="group" aria-label="Source">
              ${[["all", "All"], ["device", "Devices"], ["input", "Input"]].map(([value, label]) =>
                `<button type="button" data-console-source="${value}" aria-pressed="${value === "all"}">${label}</button>`).join("")}
            </div>` : ""}
            <button type="button" data-console-pause>Pause</button>
            <button type="button" data-console-clear>Clear</button>
          </div>
          <div class="monitor-classes" role="group" aria-label="Traffic classes shown">
            ${["sync", "heartbeat", "points"].map(name => `<label class="monitor-class"><input type="checkbox"
              data-capture-class="${name}">${{sync: "Sync", heartbeat: "Heartbeats", points: "Points"}[name]}<span
              class="monitor-class-rate" data-class-rate="${name}"></span></label>`).join("")}
          </div>
          <details class="monitor-capture-filters">
            <summary>Capture filters</summary>
            <div class="monitor-capture-fields">
              <label>Address starts with <input data-capture-field="include" placeholder="/os/ /p/"></label>
              <label>Exclude addresses <input data-capture-field="exclude" placeholder="/os/report"></label>
              <label>Device UIDs <input data-capture-field="uids" placeholder="All devices"></label>
              <small>Shared by both panes. Space-separated prefixes and exact UIDs. Excluded traffic never enters history.</small>
            </div>
          </details>
          <small class="monitor-capture-summary" data-capture-summary></small>
          <small class="monitor-capture-loss" data-capture-loss hidden role="status"></small>
          <div class="monitor-console-log" data-console-log tabindex="0"></div>
        </div>`).join("")}
      <div id="monitor-panel-send" class="monitor-panel" role="tabpanel"
           data-monitor-panel="send">
        <form class="monitor-send-form" data-monitor-send-form>
          <label for="monitor-send-line">OSC message</label>
          <div class="monitor-send-row">
            <input id="monitor-send-line" data-monitor-send-line type="text"
                   autocomplete="off" spellcheck="false"
                   placeholder='/all/os/ping "hello"'>
            <button type="submit">Send</button>
          </div>
          <small>Types are inferred, or force them with i:, f:, s:. Quote strings containing spaces.</small>
          <output class="monitor-feedback" data-monitor-send-feedback
                  aria-live="polite"></output>
        </form>
      </div>
      <div id="monitor-panel-reports" class="monitor-panel" role="tabpanel"
           data-monitor-panel="reports">
        <form class="monitor-report-form" data-monitor-report-form>
          <label>Device
            <select data-monitor-report-device></select>
          </label>
          <label>Report name
            <input data-monitor-report-name type="text" autocomplete="off"
                   spellcheck="false" pattern="[A-Za-z0-9_-]+"
                   placeholder="level">
          </label>
          <button type="submit">Request</button>
          <output class="monitor-feedback" data-monitor-report-feedback
                  aria-live="polite"></output>
        </form>
        <p class="monitor-report-note">Patch values sent to
          <code>to-bopos-report</code> are retained in node memory as latest
          values only. Requests are one-shot; node restart clears them.</p>
        <div class="monitor-report-history" data-monitor-report-history
             aria-label="Report results"></div>
      </div>
      <div id="monitor-panel-system" class="monitor-panel" role="tabpanel"
           data-monitor-panel="system">
        <div class="monitor-system-grid">
          <section class="monitor-system-card">
            <h3>Connection</h3>
            <strong data-monitor-system="connection">disconnected</strong>
            <small>Dashboard WebSocket</small>
          </section>
          <section class="monitor-system-card">
            <h3>Execution</h3>
            <strong data-monitor-system="execution">Live</strong>
            <small data-monitor-system="mute">output safety unknown</small>
          </section>
          <section class="monitor-system-card">
            <h3>Fleet</h3>
            <strong data-monitor-system="fleet">0 / 0 online</strong>
            <small data-monitor-system="engines">0 engines alive</small>
          </section>
          <section class="monitor-system-card">
            <h3>Clock</h3>
            <strong data-monitor-system="clock">0 / 0 with 3+ samples</strong>
            <small>Refreshes each second while this panel is visible</small>
          </section>
          <section class="monitor-system-card">
            <h3>Show</h3>
            <strong data-monitor-system="show">—</strong>
            <small>current persisted document</small>
          </section>
          <section class="monitor-system-card">
            <h3>Fleet patch</h3>
            <strong data-monitor-system="patch">not set</strong>
            <small data-monitor-system="fingerprint">no desired fingerprint</small>
          </section>
          <section class="monitor-system-card">
            <h3>bopOS</h3>
            <strong data-monitor-system="version">—</strong>
            <small>Dashboard host release; details in Settings</small>
          </section>
        </div>
        <section class="monitor-system-errors" data-monitor-transport-errors hidden>
          <div class="monitor-system-errors-head">
            <h3>Transport errors</h3>
            <small data-monitor-transport-error-count></small>
          </div>
          <div class="monitor-system-error-log" data-monitor-transport-error-log
               role="log" aria-live="polite" aria-label="OSC transport errors"></div>
        </section>
        <section class="monitor-system-errors" data-monitor-supervisor-errors hidden>
          <div class="monitor-system-errors-head">
            <h3>Supervisor errors</h3>
            <small data-monitor-supervisor-error-count></small>
          </div>
          <div class="monitor-system-error-log" data-monitor-supervisor-error-log
               role="log" aria-live="polite" aria-label="Supervisor errors"></div>
        </section>
      </div>
    </div>`;
  document.querySelector(".tab-stage").after(monitor);
  document.body.classList.add("monitor-mounted");

  const headerTabs = monitor.querySelector(".monitor-tabs");
  const tabButtons = Object.fromEntries(
    [...monitor.querySelectorAll("[data-monitor-tab]")]
      .map(button => [button.dataset.monitorTab, button]));
  const panels = Object.fromEntries(
    [...monitor.querySelectorAll("[data-monitor-panel]")]
      .map(panel => [panel.dataset.monitorPanel, panel]));
  const monitorBody = monitor.querySelector(".monitor-body");
  monitorBody.replaceChildren();

  function createPane(name) {
    const pane = document.createElement("div");
    pane.className = `monitor-pane monitor-pane-${name}`;
    pane.dataset.monitorPane = name;
    pane.innerHTML = `
      <div class="monitor-pane-bar">
        <div class="monitor-pane-tabs" role="tablist"
             aria-label="${name === "left" ? "Left" : "Right"} Monitor pane"></div>
        <details class="monitor-tab-menu icon-menu">
          <summary aria-label="Monitor tab layout actions">⋯</summary>
          <div class="monitor-tab-menu-items">
            <button type="button" data-monitor-move="left">Move active left</button>
            <button type="button" data-monitor-move="right">Move active right</button>
            <button type="button" data-monitor-move="single">Return to one pane</button>
          </div>
        </details>
      </div>
      <div class="monitor-pane-content"></div>`;
    return pane;
  }

  const leftPane = createPane("left");
  const splitResize = document.createElement("div");
  splitResize.className = "monitor-split-resize";
  splitResize.dataset.monitorSplitResize = "";
  splitResize.setAttribute("role", "separator");
  splitResize.setAttribute("aria-orientation", "vertical");
  splitResize.setAttribute("aria-label", "Resize Monitor split");
  splitResize.tabIndex = 0;
  const rightPane = createPane("right");
  monitorBody.append(leftPane, splitResize, rightPane);
  const paneElements = {left: leftPane, right: rightPane};

  const consoles = {
    out: {entries: [], paused: false, filter: "", autoScroll: true, dirty: false, total: 0},
    in: {entries: [], paused: false, filter: "", autoScroll: true, dirty: false, total: 0, source: "all"},
  };
  let consoleFlush = null;
  const captureFilters = {include: [], exclude: [], uids: [], classes: [], sources: []};
  let captureReady = false;
  let capturedDirections = [];
  let captureGeneration = -1;
  let captureError = "";
  const sendHistory = [];
  let sendHistoryIndex = 0;
  let reportDevices = {};
  let systemConnected = false;
  const transportErrors = [];
  const supervisorErrors = [];
  const modules = ModulePanels.mount(panels.modules, () => {
    setActive("modules", {expand: true});
  }, updateCapture);

  function maxHeight() {
    return Math.max(MIN_HEIGHT, Math.floor(window.innerHeight * .55));
  }

  function clampHeight(value) {
    return Math.max(MIN_HEIGHT, Math.min(maxHeight(), Math.round(value)));
  }

  function saveLayout() {
    if (new URLSearchParams(location.search).has("monitor")) return;
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(layout));
    } catch (_error) {}
  }

  function applyHeight(value, persist = true) {
    layout.height = clampHeight(value);
    monitor.style.setProperty("--monitor-height", `${layout.height}px`);
    document.body.style.setProperty(
      "--monitor-reserved-height", layout.collapsed ? "45px" : `${layout.height}px`);
    monitor.querySelector(".monitor-resize").setAttribute("aria-valuenow", layout.height);
    if (persist) saveLayout();
  }

  function isWide() {
    return monitor.clientWidth >= 1000;
  }

  function paneForKind(kind) {
    return layout.panes.right.includes(kind) ? "right" : "left";
  }

  function revealTab(container, button) {
    if (!button) return;
    const bounds = container.getBoundingClientRect();
    const tab = button.getBoundingClientRect();
    if (tab.right > bounds.right) container.scrollLeft += tab.right - bounds.right;
    else if (tab.left < bounds.left) container.scrollLeft -= bounds.left - tab.left;
  }

  function renderLayout() {
    const wide = isWide();
    const split = wide && layout.panes.right.length > 0;
    monitor.classList.toggle("monitor-wide", wide);
    monitor.classList.toggle("monitor-split", split);
    monitorBody.style.gridTemplateColumns = split
      ? `${layout.splitRatio}fr 7px ${100 - layout.splitRatio}fr`
      : "minmax(0,1fr) 0 0";
    rightPane.hidden = !split;
    splitResize.hidden = !split;

    if (layout.collapsed) {
      for (const kind of MONITOR_TABS) headerTabs.append(tabButtons[kind]);
    } else {
      headerTabs.replaceChildren();
    }

    const assignments = wide
      ? layout.panes
      : {left: [...MONITOR_TABS], right: []};
    for (const paneName of ["left", "right"]) {
      const pane = paneElements[paneName];
      const tabSlot = pane.querySelector(".monitor-pane-tabs");
      const content = pane.querySelector(".monitor-pane-content");
      const kinds = assignments[paneName];
      const active = wide
        ? (kinds.includes(layout.activeByPane[paneName])
          ? layout.activeByPane[paneName] : kinds[0])
        : layout.active;
      if (wide && active) layout.activeByPane[paneName] = active;
      if (!layout.collapsed) {
        for (const kind of kinds) tabSlot.append(tabButtons[kind]);
      }
      for (const kind of kinds) {
        content.append(panels[kind]);
        panels[kind].hidden = kind !== active;
        const button = tabButtons[kind];
        const selected = kind === active;
        button.setAttribute("aria-selected", selected ? "true" : "false");
        button.tabIndex = selected ? 0 : -1;
        button.draggable = wide && !layout.collapsed;
        button.title = wide
          ? "Drag to a Monitor pane; keyboard actions are in the ⋯ menu"
          : "";
      }
      for (const action of pane.querySelectorAll("[data-monitor-move]")) {
        action.disabled = !split && action.dataset.monitorMove !== "right";
      }
      if (!layout.collapsed) revealTab(tabSlot, tabButtons[active]);
    }
    if (layout.collapsed) {
      for (const kind of MONITOR_TABS) {
        const selected = kind === layout.active;
        tabButtons[kind].setAttribute("aria-selected", selected ? "true" : "false");
        tabButtons[kind].tabIndex = selected ? 0 : -1;
        tabButtons[kind].draggable = false;
      }
      revealTab(headerTabs, tabButtons[layout.active]);
    }
    updateCapture();
  }

  function captureVisible(kind) {
    return !layout.collapsed && !document.hidden && !panels[kind].hidden
      && !panels[kind].closest("[data-monitor-pane]").hidden;
  }

  function addConsoleNote(kind, line) {
    const state = consoles[kind];
    state.entries.push({line});
    if (state.entries.length > CONSOLE_LIMIT) state.entries.shift();
    state.dirty = true;
    scheduleConsoleFlush();
  }

  function updateCapture() {
    if (!captureReady) return;
    const directions = ["out", "in"].filter(kind => captureVisible(kind) && !consoles[kind].paused);
    for (const kind of directions) {
      if (!capturedDirections.includes(kind)) addConsoleNote(kind,
        "Capture started; hidden or paused traffic was not retained.");
    }
    capturedDirections = directions;
    ws.requestCapture({...captureFilters, directions, clock: captureVisible("system"),
      modules: modules.selection(captureVisible("modules"))});
    if (captureGeneration !== ws.generation) {
      captureGeneration = ws.generation;
      for (const kind of ["out", "in"]) {
        Object.assign(consoles[kind], {dropped: 0, truncated: 0, pendingGap: 0, clearDropped: 0, clearTruncated: 0});
        consolePanel(kind).querySelector("[data-capture-loss]").hidden = true;
      }
    }
    for (const kind of ["out", "in"]) {
      const summary = consolePanel(kind).querySelector("[data-capture-summary]");
      if (consoles[kind].paused) summary.textContent = "Capture paused; no history is collected.";
      else if (summary.textContent.startsWith("Capture paused")) summary.textContent = "";
    }
  }

  function setActive(kind, {expand = false, persist = true} = {}) {
    if (!MONITOR_TABS.includes(kind)) return;
    layout.active = kind;
    layout.activeByPane[paneForKind(kind)] = kind;
    if (expand) setCollapsed(false, false);
    renderLayout();
    if (persist) saveLayout();
  }

  function setCollapsed(collapsed, persist = true) {
    layout.collapsed = Boolean(collapsed);
    monitor.classList.toggle("is-collapsed", layout.collapsed);
    const button = monitor.querySelector("[data-monitor-collapse]");
    button.setAttribute("aria-expanded", layout.collapsed ? "false" : "true");
    button.setAttribute("aria-label", layout.collapsed ? "Expand Monitor" : "Collapse Monitor");
    button.textContent = layout.collapsed ? "⌃" : "⌄";
    document.body.style.setProperty(
      "--monitor-reserved-height", layout.collapsed ? "45px" : `${layout.height}px`);
    renderLayout();
    if (persist) saveLayout();
  }

  function moveTab(kind, target) {
    if (!MONITOR_TABS.includes(kind)) return;
    if (target === "single") {
      layout.panes.left = [...layout.panes.left, ...layout.panes.right]
        .filter((value, index, values) => values.indexOf(value) === index);
      layout.panes.right = [];
      layout.activeByPane.left = kind;
      layout.activeByPane.right = null;
    } else {
      layout.panes.left = layout.panes.left.filter(value => value !== kind);
      layout.panes.right = layout.panes.right.filter(value => value !== kind);
      layout.panes[target].push(kind);
      layout.activeByPane[target] = kind;
      if (!layout.panes.left.length) {
        layout.panes.left = [...layout.panes.right];
        layout.panes.right = [];
        layout.activeByPane.left = kind;
        layout.activeByPane.right = null;
      }
      if (!layout.panes.right.length) layout.activeByPane.right = null;
    }
    layout.active = kind;
    renderLayout();
    saveLayout();
  }

  function filterTerms(text) {
    return text.trim().toLowerCase().split(/\s+/).filter(Boolean).map(term => {
      const negated = term.startsWith("!");
      const body = negated ? term.slice(1) : term;
      const pattern = new RegExp(body.split("*").map(part =>
        part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".*"));
      return {negated, pattern};
    }).filter(term => term.pattern.source !== "(?:)");
  }

  const SOURCE_WIDTH = 18;
  // Floats arrive at full float32 width (5.480000019073486 for a sent 5.48);
  // show six significant figures, as the dashboard rounds its own sends.
  // Display only: nothing on the wire changes.
  const displayValue = value => (typeof value === "number" && !Number.isInteger(value)
    ? String(+value.toPrecision(6)) : String(value));
  const escapeText = value => String(value).replace(/[&<>]/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;"}[char]));

  // Who sent an Incoming line: an outside app on the input port, a device by
  // its name, or the bare address when nothing in the payload names a device.
  function sourceLabel(entry) {
    if (entry.origin === "input") return `input ${entry.source || ""}`;
    const device = installation.devices?.[entry.uid];
    if (!device) return entry.source || "";
    return (device.virtual ? "sim " : "") + DeviceIdentity.primary(device, installation);
  }

  function outcomeText(outcome) {
    if (!outcome) return "";
    if (outcome.kind === "rejected") return `⚠ rejected: ${outcome.reason}`;
    const sent = outcome.address ? `→ ${outcome.address}` : "";
    const clamps = (outcome.clamps || []).map(clamp => `clamped ${clamp.replace(" clamped to ", " to ")}`).join(", ");
    const note = outcome.note ? `⚠ ${outcome.note}` : "";
    return [sent, clamps, note].filter(Boolean).join("  ·  ");
  }

  function consoleEntry(kind, entry) {
    const stamp = new Date(entry.ts * 1000).toLocaleTimeString("en-GB", {hour12: false})
      + "." + String(Math.floor((entry.ts % 1) * 1000)).padStart(3, "0");
    const args = (entry.args || []).map(displayValue).join(" ");
    const omitted = entry.truncated ? `  [preview shortened: ${entry.omitted_bytes} bytes${entry.omitted_values ? `, ${entry.omitted_values} values` : ""} omitted]` : "";
    const message = `${entry.address}${args ? "  " + args : ""}`;
    if (kind === "out") {
      const line = `${stamp}  ${message}  -> ${entry.target || ""}${omitted}`;
      return {line, html: escapeText(line)};
    }
    let source = sourceLabel(entry);
    if (source.length > SOURCE_WIDTH) source = source.slice(0, SOURCE_WIDTH - 1) + "…";
    source = source.padEnd(SOURCE_WIDTH);
    const origin = entry.origin === "input" ? "input" : "device";
    const outcome = outcomeText(entry.outcome);
    const indent = " ".repeat(stamp.length + 2 + SOURCE_WIDTH + 2);
    return {
      origin,
      line: `${stamp}  ${source}  ${message}${omitted}${outcome ? "\n" + indent + outcome : ""}`,
      html: `<span class="monitor-line-time">${stamp}</span>  <span class="monitor-line-source is-${origin}">${escapeText(source)}</span>  `
        + `<span class="monitor-line-message">${escapeText(message + omitted)}</span>`
        + (outcome ? `<span class="monitor-line-outcome${entry.outcome.kind === "rejected" || entry.outcome.note ? " is-rejected" : ""}">${escapeText(outcome)}</span>` : ""),
    };
  }

  function consolePanel(kind) {
    return monitor.querySelector(`[data-console="${kind}"]`);
  }

  function renderConsole(kind) {
    const state = consoles[kind];
    const panel = consolePanel(kind);
    const log = panel.querySelector("[data-console-log]");
    let lines = state.entries;
    if (kind === "in" && state.source !== "all") {
      lines = lines.filter(entry => !entry.origin || entry.origin === state.source);
    }
    let terms;
    try {
      terms = filterTerms(state.filter);
    } catch (_error) {
      terms = [];
    }
    if (terms.length) {
      lines = lines.filter(entry => {
        const lower = entry.line.toLowerCase();
        return terms.every(term =>
          term.negated ? !term.pattern.test(lower) : term.pattern.test(lower));
      });
    }
    const visibleLines = lines.slice(-CONSOLE_VISIBLE);
    log.innerHTML = visibleLines.map(entry =>
      `<div class="monitor-line">${entry.html || escapeText(entry.line)}</div>`).join("");
    if (state.autoScroll) log.scrollTop = log.scrollHeight;
    state.dirty = false;
  }

  function scheduleConsoleFlush() {
    if (consoleFlush !== null) return;
    consoleFlush = requestAnimationFrame(() => {
      consoleFlush = null;
      for (const kind of ["out", "in"]) {
        if (consoles[kind].dirty && !consoles[kind].paused) renderConsole(kind);
      }
    });
  }

  function pushConsole(kind, data) {
    if (!data || typeof data.address !== "string") return;
    const state = consoles[kind];
    if (state.paused || !capturedDirections.includes(kind)) return;
    if (state.pendingGap) {
      addConsoleNote(kind, `${state.pendingGap} matching messages dropped`);
      state.pendingGap = 0;
    }
    state.total += 1;
    state.entries.push(consoleEntry(kind, data));
    if (state.entries.length > CONSOLE_LIMIT) state.entries.shift();
    state.dirty = true;
    if (!state.paused) scheduleConsoleFlush();
  }

  monitor.addEventListener("input", event => {
    const panel = event.target.closest("[data-console]");
    if (!panel || !event.target.matches("[data-console-filter]")) return;
    const state = consoles[panel.dataset.console];
    state.filter = event.target.value;
    renderConsole(panel.dataset.console);
  });

  monitor.addEventListener("change", event => {
    const field = event.target.dataset.captureField;
    const rawClass = event.target.dataset.captureClass;
    if (!field && !rawClass) return;
    if (field) {
      captureFilters[field] = event.target.value.trim().split(/\s+/).filter(Boolean);
      for (const input of monitor.querySelectorAll(`[data-capture-field="${field}"]`)) input.value = event.target.value;
    } else {
      const classes = new Set(captureFilters.classes);
      event.target.checked ? classes.add(rawClass) : classes.delete(rawClass);
      captureFilters.classes = [...classes].sort();
      for (const input of monitor.querySelectorAll(`[data-capture-class="${rawClass}"]`)) input.checked = event.target.checked;
    }
    for (const kind of capturedDirections) addConsoleNote(kind, "Capture filters changed; earlier history is unchanged.");
    updateCapture();
  });
  document.addEventListener("visibilitychange", updateCapture);

  monitor.addEventListener("click", event => {
    const tab = event.target.closest("[data-monitor-tab]");
    if (tab) {
      setActive(tab.dataset.monitorTab, {expand: true});
      return;
    }
    if (event.target.closest("[data-monitor-collapse]")) {
      setCollapsed(!layout.collapsed);
      return;
    }
    const move = event.target.closest("[data-monitor-move]");
    if (move) {
      const paneName = move.closest("[data-monitor-pane]").dataset.monitorPane;
      const kind = isWide()
        ? layout.activeByPane[paneName] : layout.active;
      moveTab(kind, move.dataset.monitorMove);
      move.closest("details").open = false;
      tabButtons[kind].focus();
      return;
    }
    const panel = event.target.closest("[data-console]");
    if (!panel) return;
    const state = consoles[panel.dataset.console];
    const source = event.target.closest("[data-console-source]");
    if (source) {
      state.source = source.dataset.consoleSource;
      // The filter also narrows what the dashboard collects (Bob, 2026-12-04),
      // so a busy fleet can't push input lines out of the history.
      captureFilters.sources = {all: [], device: ["devices"], input: ["input"]}[state.source];
      addConsoleNote("in", "Source filter changed; earlier history is unchanged.");
      updateCapture();
      for (const button of panel.querySelectorAll("[data-console-source]")) {
        button.setAttribute("aria-pressed", button === source ? "true" : "false");
      }
      renderConsole(panel.dataset.console);
      return;
    }
    if (event.target.matches("[data-console-pause]")) {
      state.paused = !state.paused;
      event.target.textContent = state.paused ? "Resume" : "Pause";
      if (state.paused) addConsoleNote(panel.dataset.console, "Capture paused; no history is collected.");
      updateCapture();
      if (!state.paused) renderConsole(panel.dataset.console);
    }
    if (event.target.matches("[data-console-clear]")) {
      state.entries = [];
      state.total = 0;
      state.clearDropped = state.dropped;
      state.clearTruncated = state.truncated;
      state.pendingGap = 0;
      panel.querySelector("[data-capture-loss]").hidden = true;
      renderConsole(panel.dataset.console);
    }
  });

  monitor.addEventListener("keydown", event => {
    const tab = event.target.closest("[data-monitor-tab]");
    if (!tab) return;
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const pane = tab.closest("[data-monitor-pane]")?.dataset.monitorPane;
    const kinds = isWide() && pane ? layout.panes[pane] : MONITOR_TABS;
    let index = kinds.indexOf(tab.dataset.monitorTab);
    if (event.key === "ArrowLeft") index = (index - 1 + kinds.length) % kinds.length;
    if (event.key === "ArrowRight") index = (index + 1) % kinds.length;
    if (event.key === "Home") index = 0;
    if (event.key === "End") index = kinds.length - 1;
    setActive(kinds[index], {expand: true});
    monitor.querySelector(`[data-monitor-tab="${kinds[index]}"]`).focus();
  });

  monitor.addEventListener("dragstart", event => {
    const tab = event.target.closest("[data-monitor-tab]");
    if (!tab || !isWide() || layout.collapsed) {
      event.preventDefault();
      return;
    }
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/x-bopos-monitor-tab", tab.dataset.monitorTab);
    tab.classList.add("monitor-tab-dragging");
    monitor.classList.add("monitor-drag-active");
    if (!layout.panes.right.length) {
      rightPane.hidden = false;
      splitResize.hidden = true;
      monitorBody.style.gridTemplateColumns = "minmax(0,1fr) 0 minmax(0,1fr)";
    }
  });
  monitor.addEventListener("dragover", event => {
    const pane = event.target.closest("[data-monitor-pane]");
    if (!pane || !monitor.classList.contains("monitor-drag-active")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    for (const candidate of monitor.querySelectorAll("[data-monitor-pane]")) {
      candidate.classList.toggle("monitor-drop-target", candidate === pane);
    }
  });
  monitor.addEventListener("drop", event => {
    const pane = event.target.closest("[data-monitor-pane]");
    if (!pane) return;
    event.preventDefault();
    const kind = event.dataTransfer.getData("text/x-bopos-monitor-tab");
    moveTab(kind, pane.dataset.monitorPane);
  });
  monitor.addEventListener("dragend", () => {
    monitor.classList.remove("monitor-drag-active");
    for (const element of monitor.querySelectorAll(
      ".monitor-tab-dragging,.monitor-drop-target")) {
      element.classList.remove("monitor-tab-dragging", "monitor-drop-target");
    }
    renderLayout();
  });

  monitor.addEventListener("scroll", event => {
    const log = event.target;
    if (!log.matches?.("[data-console-log]")) return;
    const panel = log.closest("[data-console]");
    consoles[panel.dataset.console].autoScroll =
      log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
  }, true);

  const sendForm = panels.send.querySelector("[data-monitor-send-form]");
  const sendLine = panels.send.querySelector("[data-monitor-send-line]");
  const sendFeedback = panels.send.querySelector("[data-monitor-send-feedback]");
  sendForm.addEventListener("submit", event => {
    event.preventDefault();
    if (installation.performance) return;
    try {
      const message = window.OscMessage.parseLine(sendLine.value);
      const command = sendLine.value.trim();
      if (command && sendHistory.at(-1) !== command) sendHistory.push(command);
      sendHistoryIndex = sendHistory.length;
      ws.send("monitor_send", message);
      sendFeedback.textContent = "Sending…";
      sendFeedback.classList.remove("error");
    } catch (error) {
      sendFeedback.textContent = error.message;
      sendFeedback.classList.add("error");
    }
  });
  sendLine.addEventListener("keydown", event => {
    if (!["ArrowUp", "ArrowDown"].includes(event.key) || !sendHistory.length) return;
    event.preventDefault();
    sendHistoryIndex += event.key === "ArrowUp" ? -1 : 1;
    sendHistoryIndex = Math.max(0, Math.min(sendHistory.length, sendHistoryIndex));
    sendLine.value = sendHistoryIndex === sendHistory.length
      ? "" : sendHistory[sendHistoryIndex];
    sendLine.setSelectionRange(sendLine.value.length, sendLine.value.length);
  });
  ws.on("monitor_send_result", result => {
    sendFeedback.textContent = result?.ok ? "Sent." : result?.error || "Send failed.";
    sendFeedback.classList.toggle("error", !result?.ok);
  });

  const reportForm = panels.reports.querySelector("[data-monitor-report-form]");
  const reportDevice = panels.reports.querySelector("[data-monitor-report-device]");
  const reportName = panels.reports.querySelector("[data-monitor-report-name]");
  const reportFeedback = panels.reports.querySelector("[data-monitor-report-feedback]");
  const reportHistory = panels.reports.querySelector("[data-monitor-report-history]");

  function renderReportTargets(state) {
    reportDevices = state?.devices || reportDevices;
    const selected = reportDevice.value;
    reportDevice.replaceChildren();
    const devices = Object.values(reportDevices)
      .filter(device => !device.virtual)
      .sort((left, right) => Number(left.id ?? -1) - Number(right.id ?? -1)
        || String(left.alias || left.hostname || left.uid)
          .localeCompare(String(right.alias || right.hostname || right.uid)));
    if (!devices.length) {
      const option = new Option("No physical Devices", "");
      option.disabled = true;
      option.selected = true;
      reportDevice.add(option);
      return;
    }
    for (const device of devices) {
      const assigned = Number(device.id) >= 0;
      const online = Boolean(device.online);
      const name = device.alias || device.hostname || device.uid;
      const suffix = !assigned ? " · unassigned" : !online ? " · offline" : ` · Seat ${device.id}`;
      const option = new Option(`${name}${suffix}`, device.uid);
      option.disabled = !assigned || !online;
      reportDevice.add(option);
    }
    const restored = [...reportDevice.options].find(
      option => option.value === selected && !option.disabled);
    const first = [...reportDevice.options].find(option => !option.disabled);
    if (restored) restored.selected = true;
    else if (first) first.selected = true;
  }

  function appendReportResult(result) {
    const device = reportDevices[result?.uid] || {};
    const row = document.createElement("article");
    row.className = `monitor-report-result${result?.ok ? "" : " error"}`;
    const heading = document.createElement("strong");
    heading.textContent = `${result?.name || "report"} · ${
      device.alias || device.hostname || `Seat ${result?.id ?? "?"}`}`;
    const values = document.createElement("code");
    values.textContent = result?.ok
      ? (result.values || []).map(value => `${value.type}:${String(value.value)}`).join(" ")
        || "(empty)"
      : result?.error || "No value returned.";
    const time = document.createElement("time");
    const received = Number(result?.ts) * 1000;
    time.textContent = Number.isFinite(received)
      ? new Date(received).toLocaleTimeString("en-GB", {hour12: false}) : "";
    row.append(heading, values, time);
    reportHistory.prepend(row);
    while (reportHistory.children.length > 50) reportHistory.lastElementChild.remove();
  }

  reportForm.addEventListener("submit", event => {
    event.preventDefault();
    if (installation.performance) return;
    if (!reportForm.reportValidity()) return;
    const uid = reportDevice.value;
    const name = reportName.value.trim();
    if (!uid || !name) {
      reportFeedback.textContent = "Choose an assigned online Device and report name.";
      reportFeedback.classList.add("error");
      return;
    }
    reportFeedback.textContent = "Requesting…";
    reportFeedback.classList.remove("error");
    ws.send("monitor_probe", {uid, name});
  });
  ws.on("monitor_probe_status", result => {
    if (result?.ok) return;
    reportFeedback.textContent = result?.error || "Report request failed.";
    reportFeedback.classList.add("error");
  });
  ws.on("probe_result", result => {
    reportFeedback.textContent = result?.ok ? "Received." : result?.error || "No value returned.";
    reportFeedback.classList.toggle("error", !result?.ok);
    appendReportResult(result);
  });
  ws.on("state", renderReportTargets);
  ws.on("state", state => {
    for (const form of [sendForm, reportForm]) {
      form.querySelectorAll("input, select, button").forEach(control=>{
        control.disabled=state.performance===true;
      });
    }
  });
  ws.on("device_update", () => renderReportTargets({devices: installation.devices}));
  ws.on("device_offline", () => renderReportTargets({devices: installation.devices}));

  function systemText(name, value) {
    const target = panels.system.querySelector(`[data-monitor-system="${name}"]`);
    if (target) target.textContent = value;
  }

  function renderSystem(state = installation) {
    const devices = Object.values(state?.devices || {}).filter(device => !device.virtual);
    const online = devices.filter(device => device.online);
    const engines = online.filter(device => Number(device.engine_alive) === 1).length;
    const clocked = online.filter(device => Number(device.sync?.samples) >= 3).length;
    const mode = state?.supervisor?.mode || "off";
    const modeName = mode === "simulate" ? "Simulation"
      : mode === "edit" ? "Patch Edit" : "Live";
    const patch = state?.fleet_patch || {};
    systemText("connection", systemConnected ? "connected" : "disconnected");
    systemText("execution", modeName);
    systemText("mute", state?.muted ? "MUTE ALL active" : "output safety open");
    systemText("fleet", `${online.length} / ${devices.length} online`);
    systemText("engines", `${engines} engine${engines === 1 ? "" : "s"} alive`);
    systemText("clock", `${clocked} / ${online.length} with 3+ samples`);
    systemText("patch", patch.name || "not set");
    systemText("fingerprint", patch.fingerprint
      ? `fingerprint …${String(patch.fingerprint).slice(-8)}`
      : "no desired fingerprint");
    systemText("version", state?.host_version ? releaseShort(state.host_version) : "—");
  }

  function renderTransportErrors() {
    const section = panels.system.querySelector("[data-monitor-transport-errors]");
    const count = section.querySelector("[data-monitor-transport-error-count]");
    const output = section.querySelector("[data-monitor-transport-error-log]");
    section.hidden = transportErrors.length === 0;
    count.textContent = `${transportErrors.length} recent`;
    output.textContent = transportErrors.map(entry => {
      const date = new Date(Number(entry.ts || 0) * 1000);
      const stamp = date.toLocaleTimeString("en-GB", {hour12: false})
        + "." + String(date.getMilliseconds()).padStart(3, "0");
      const destination = `${entry.destination || "?"}:${entry.port || "?"}`;
      const errorName = entry.errno == null ? "error" : `errno ${entry.errno}`;
      return `${stamp}  ${entry.address || "OSC send"}  -> ${destination}  `
        + `${errorName}: ${entry.message || "send failed"}`;
    }).join("\n");
    output.scrollTop = output.scrollHeight;
  }

  function renderSupervisorErrors() {
    const section = panels.system.querySelector("[data-monitor-supervisor-errors]");
    const count = section.querySelector("[data-monitor-supervisor-error-count]");
    const output = section.querySelector("[data-monitor-supervisor-error-log]");
    section.hidden = supervisorErrors.length === 0;
    count.textContent = `${supervisorErrors.length} recent`;
    output.textContent = supervisorErrors.map(entry => {
      const date = new Date(Number(entry.ts || 0) * 1000);
      const stamp = date.toLocaleTimeString("en-GB", {hour12: false})
        + "." + String(date.getMilliseconds()).padStart(3, "0");
      const mode = entry.mode === "simulate" ? "Simulation"
        : entry.mode === "edit" ? "Patch Edit" : String(entry.mode || "supervisor");
      const head = `${stamp}  ${mode} exited (rc ${entry.returncode ?? "?"})`;
      const lines = Array.isArray(entry.lines) ? entry.lines : [];
      const body = lines.length ? lines : [entry.cause || "no output captured"];
      return [head, ...body.map(line => `    ${line}`)].join("\n");
    }).join("\n");
    output.scrollTop = output.scrollHeight;
  }

  ws.on("connection", connected => {
    systemConnected = Boolean(connected);
    if (connected) {
      for (const kind of ["out", "in"]) addConsoleNote(kind, "Connection opened; capture starts a new history period.");
      captureGeneration = -1;
      updateCapture();
    } else {
      for (const kind of capturedDirections) addConsoleNote(kind, "Connection lost; traffic during the gap is unknown.");
    }
    renderSystem();
  });
  ws.on("state", renderSystem);
  // The project's one show (66-projects): always present, named by its document.
  ws.on("show", show => systemText("show", show?.name || "—"));
  ws.on("osc_transport_error", data => {
    transportErrors.push(data || {});
    if (transportErrors.length > TRANSPORT_ERROR_LIMIT) transportErrors.shift();
    renderTransportErrors();
  });
  ws.on("supervisor_error", data => {
    supervisorErrors.push(data || {});
    if (supervisorErrors.length > SUPERVISOR_ERROR_LIMIT) supervisorErrors.shift();
    renderSupervisorErrors();
  });
  for (const event of ["device_update", "device_offline", "heartbeat", "report",
                       "distribution", "show", "show_playback"]) {
    ws.on(event, () => renderSystem());
  }

  const resize = monitor.querySelector(".monitor-resize");
  resize.addEventListener("pointerdown", event => {
    if (layout.collapsed) return;
    event.preventDefault();
    const startY = event.clientY;
    const startHeight = layout.height;
    resize.setPointerCapture(event.pointerId);
    const move = moveEvent => applyHeight(startHeight + startY - moveEvent.clientY, false);
    const finish = finishEvent => {
      resize.removeEventListener("pointermove", move);
      resize.removeEventListener("pointerup", finish);
      resize.removeEventListener("pointercancel", finish);
      if (resize.hasPointerCapture(finishEvent.pointerId)) {
        resize.releasePointerCapture(finishEvent.pointerId);
      }
      saveLayout();
    };
    resize.addEventListener("pointermove", move);
    resize.addEventListener("pointerup", finish);
    resize.addEventListener("pointercancel", finish);
  });
  resize.addEventListener("keydown", event => {
    if (!["ArrowUp", "ArrowDown"].includes(event.key) || layout.collapsed) return;
    event.preventDefault();
    applyHeight(layout.height + (event.key === "ArrowUp" ? 20 : -20));
  });
  splitResize.addEventListener("pointerdown", event => {
    if (!monitor.classList.contains("monitor-split")) return;
    event.preventDefault();
    const startX = event.clientX;
    const startRatio = layout.splitRatio;
    const width = monitorBody.getBoundingClientRect().width;
    splitResize.setPointerCapture(event.pointerId);
    const move = moveEvent => {
      layout.splitRatio = Math.max(
        30, Math.min(70, startRatio + ((moveEvent.clientX - startX) / width) * 100));
      renderLayout();
    };
    const finish = finishEvent => {
      splitResize.removeEventListener("pointermove", move);
      splitResize.removeEventListener("pointerup", finish);
      splitResize.removeEventListener("pointercancel", finish);
      if (splitResize.hasPointerCapture(finishEvent.pointerId)) {
        splitResize.releasePointerCapture(finishEvent.pointerId);
      }
      saveLayout();
    };
    splitResize.addEventListener("pointermove", move);
    splitResize.addEventListener("pointerup", finish);
    splitResize.addEventListener("pointercancel", finish);
  });
  splitResize.addEventListener("keydown", event => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)
        || !monitor.classList.contains("monitor-split")) return;
    event.preventDefault();
    layout.splitRatio = Math.max(
      30, Math.min(70, layout.splitRatio + (event.key === "ArrowRight" ? 5 : -5)));
    renderLayout();
    saveLayout();
  });
  new ResizeObserver(() => renderLayout()).observe(monitor);
  window.addEventListener("resize", () => applyHeight(layout.height, false));

  captureReady = true;
  window.MonitorDock = {expand: () => setCollapsed(false), collapse: () => setCollapsed(true)};
  applyHeight(layout.height, false);
  setCollapsed(layout.collapsed, false);
  setActive(layout.active, {persist: false});
  for (const kind of ["out", "in"]) renderConsole(kind);
  ws.on("osc_out", data => pushConsole("out", data));
  ws.on("osc_in", data => pushConsole("in", data));
  ws.on("capture_status", data => {
    captureError = data.error || "";
    if (!data.error) return;
    for (const key of Object.keys(captureFilters)) captureFilters[key] = ws.capture[key];
    for (const input of monitor.querySelectorAll("[data-capture-field]")) {
      input.value = captureFilters[input.dataset.captureField].join(" ");
    }
    for (const input of monitor.querySelectorAll("[data-capture-class]")) {
      input.checked = captureFilters.classes.includes(input.dataset.captureClass);
    }
    const accepted = {"": "all", devices: "device", input: "input"}[captureFilters.sources.join("")] || "all";
    consoles.in.source = accepted;
    for (const button of monitor.querySelectorAll("[data-console-source]")) {
      button.setAttribute("aria-pressed", button.dataset.consoleSource === accepted ? "true" : "false");
    }
    capturedDirections = ws.capture.directions;
    for (const kind of ["out", "in"]) {
      const warning = consolePanel(kind).querySelector("[data-capture-loss]");
      warning.hidden = false;
      warning.textContent = `⚠ ${data.error} Previous capture selection remains active.`;
    }
  });
  ws.on("capture_counters", status => {
    for (const kind of ["out", "in"]) {
      const state = consoles[kind], counts = status[kind] || {};
      state.dropped = counts.dropped_since_subscribe || 0;
      state.truncated = counts.truncated || 0;
      state.pendingGap = (state.pendingGap || 0) + (counts.dropped_interval || 0);
      const dropped = state.dropped - (state.clearDropped || 0);
      const truncated = state.truncated - (state.clearTruncated || 0);
      const warning = consolePanel(kind).querySelector("[data-capture-loss]");
      warning.hidden = !dropped && !truncated && !captureError;
      warning.textContent = captureError ? `⚠ ${captureError} Previous capture selection remains active.`
        : `⚠ ${dropped} matching messages dropped · ${truncated} previews shortened`;
      if (status.rates && !state.paused) {
        const rates = status.rates[kind] || {};
        const summary = consolePanel(kind).querySelector("[data-capture-summary]");
        for (const name of ["sync", "heartbeat", "points"]) {
          const rate = rates[name] || 0;
          const chip = consolePanel(kind).querySelector(`[data-class-rate="${name}"]`);
          chip.textContent = rate ? `${rate < 10 ? rate.toFixed(1) : Math.round(rate)}/s` : "";
        }
        summary.textContent = `${counts.filtered || 0} filtered · ${counts.unattributed || 0} unattributed`;
      }
    }
  });
  const windowParams = new URLSearchParams(location.search);
  if (["dock", "panel"].includes(windowParams.get("monitor"))) {
    document.body.classList.add("monitor-window");
    if (windowParams.get("monitor") === "panel") {
      document.body.classList.add("monitor-window-panel");
    }
    ws.requestCapture({map: false});
    setCollapsed(false, false);
    setActive(windowParams.get("monitor") === "panel" ? "modules" : layout.active, {persist: false});
    let restored = false;
    ws.on("state", () => {
      if (restored) return;
      const choices = windowParams.getAll("module").flatMap(value => {
        try { const choice = JSON.parse(value); return Array.isArray(choice) && choice.length === 2 ? [choice] : []; }
        catch (_error) { return []; }
      });
      if (choices.some(([uid, name]) => uid === "simulated"
        ? !installation.editor?.io_modules?.some(row => row.name === name)
        : !installation.devices?.[uid]?.report?.io?.modules?.[name])) return;
      restored = true;
      for (const [uid, name] of choices) window.ModulesMonitor.toggle(uid, name, true, false);
    });
  }
  ws.on("clock_summary", data => {
    for (const [uid, sync] of Object.entries(data.devices || {})) {
      if (installation.devices?.[uid]) installation.devices[uid].sync = sync;
    }
    renderSystem();
  });
})();
