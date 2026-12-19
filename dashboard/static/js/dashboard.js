let installation = { devices: {} };
let selected = null;
let selectedSeat = null;
let selectedGroup = null;
let focusedGroup = null;
let visibleGroups = [null, null, null, null];
let groupMemberFilter = "";
let seatRosterFilter = "";
let deviceNameFilter = "";
let seatSidebarMode = "seats";
let groupMessage = "";
let muted = false;
let master = 1.0;
const heartbeats = new Map();
// Local receipt times (performance.now) of the last heartbeat per uid. A
// re-render only shows a pulse that a real heartbeat started in the last
// HEARTBEAT_PULSE_MS, resumed part-way, so clicking a device does not flash
// every row.
const heartbeatSeenAt = new Map();
const HEARTBEAT_PULSE_MS = 550;
function heartbeatBlip(uid) {
  const heartbeatAt = heartbeats.get(uid);
  const elapsed = performance.now() - (heartbeatSeenAt.get(uid) ?? -Infinity);
  const pulsing = elapsed < HEARTBEAT_PULSE_MS;
  return `<i class="heartbeat-blip${pulsing ? " pulse" : ""}"${
    pulsing ? ` style="animation-delay:-${Math.round(elapsed)}ms"` : ""}${
    heartbeatAt ? ` data-heartbeat-at="${esc(heartbeatAt)}"` : ""} aria-hidden="true"></i>`;
}
// Clicking a roster status dot identifies the device (83). The pulse is
// timed from the click, like heartbeatBlip, so a re-render mid-pulse keeps it.
const identifySentAt = new Map();
const IDENTIFY_PULSE_MS = 1200;
function identifyDot(d, status, attrs = "") {
  const canIdentify = d.online && !d.virtual;
  const elapsed = performance.now() - (identifySentAt.get(d.uid) ?? -Infinity);
  const pulsing = elapsed < IDENTIFY_PULSE_MS;
  return `<i class="dot ${status}${canIdentify ? " identify-dot" : ""}${pulsing ? " identify-pulse" : ""}"${
    pulsing ? ` style="animation-delay:-${Math.round(elapsed)}ms"` : ""}${
    canIdentify ? ` data-identify-uid="${esc(d.uid)}"${attrs ? "" : ' title="Identify"'}` : ""}${attrs ? ` ${attrs}` : ""}></i>`;
}
function sendIdentify(uid) {
  identifySentAt.set(uid, performance.now());
  ws.send("identify", { uid });
  render();
}
const seatBindingDrafts = new Map();
const logDestinationDrafts = new Map(); // uid -> unsaved log destination choice
let patchFilter = "";
let distribution = { assets: [], patches: [] };
let assetFeedback = "";
let assetFeedbackPending = null;
let deviceFilter = "all";
// Roster order is chosen, never driven by heartbeats: sorting by last_seen made
// rows swap places every few seconds. Name and uid break ties so equal keys
// stay put. The choice is a per-viewer convenience.
const DEVICE_SORT = "bopos.device-sort";
let deviceSort = (() => {
  try {
    return localStorage.getItem(DEVICE_SORT) || "name";
  } catch (_error) {
    return "name";
  }
})();
let editorPatchChoice = null;
let manifestDraft = null;
let manifestBaseline = null;
let manifestDirty = false;
let manifestFeedback = "";
let manifestDrag = null;
const REMOTE_COMMANDS = ["restart-engine", "updatebopos", "reboot", "shutdown"];
let remoteCommandDraft = null;
let remoteCommandSaving = false;
let remoteCommandFeedback = "";
let pendingCreatedPatch = null;
const $ = (selector) => document.querySelector(selector);
const esc = (value) =>
  String(value ?? "—").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const Identity = window.DeviceIdentity;
const performanceActive = () => installation.performance === true;
$("#performance-toggle").onclick = () => ws.send("set_performance", { active: !performanceActive() });

async function copyFullIdentity(button) {
  const value = button.dataset.copyIdentity;
  let copied = false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      copied = true;
    }
  } catch (_error) {}
  if (!copied) {
    const input = document.createElement("textarea");
    input.value = value;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.append(input);
    input.select();
    try {
      copied = document.execCommand("copy");
    } catch (_error) {}
    input.remove();
  }
  const feedback = button.querySelector(".copy-feedback");
  if (feedback) {
    feedback.textContent = copied ? "Copied" : "Copy failed";
    setTimeout(() => {
      if (feedback.isConnected) feedback.textContent = "";
    }, 1400);
  }
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy-identity]");
  if (button) copyFullIdentity(button);
});
const GROUP_SLOTS = window.GroupSlots.palette;
const TAB_NAMES = ["show", "control", "seats", "devices", "patches", "assets", "osc", "settings"];
// The Control tab was called Dashboard until 2026-07-25 (37/10). Existing
// bookmarks and links still say #dashboard, so keep resolving it.
const TAB_ALIASES = { dashboard: "control" };
function tabFromHash(hash) {
  const name = TAB_ALIASES[hash] || hash;
  return TAB_NAMES.includes(name) ? name : null;
}
let activeTab = tabFromHash(location.hash.slice(1)) || "show";

function activateTab(name, updateHash = true) {
  if (!TAB_NAMES.includes(name)) name = "show";
  activeTab = name;
  document.querySelectorAll("[data-tab]").forEach((button) => {
    const active = button.dataset.tab === name;
    button.setAttribute("aria-selected", active ? "true" : "false");
    button.tabIndex = active ? 0 : -1;
  });
  document.querySelectorAll("[data-tab-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.tabPanel !== name;
  });
  if (updateHash) history.replaceState(null, "", `#${name}`);
  window.scrollTo(0, 0);
  if (name === "seats" && installation.room)
    requestAnimationFrame(() => Spatial.render(installation, selectedSeat, selectSeat, ws, groupView()));
}
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.onclick = () => activateTab(button.dataset.tab);
  button.onkeydown = (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    let index = TAB_NAMES.indexOf(activeTab);
    if (event.key === "ArrowLeft") index = (index - 1 + TAB_NAMES.length) % TAB_NAMES.length;
    if (event.key === "ArrowRight") index = (index + 1) % TAB_NAMES.length;
    if (event.key === "Home") index = 0;
    if (event.key === "End") index = TAB_NAMES.length - 1;
    activateTab(TAB_NAMES[index]);
    $(`[data-tab="${TAB_NAMES[index]}"]`)?.focus();
  };
});
window.addEventListener("hashchange", () => activateTab(tabFromHash(location.hash.slice(1)) || "show", false));
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || activeTab !== "seats" || event.target.matches("input,select,textarea")) return;
  if (focusedGroup !== null) {
    focusedGroup = null;
    renderGroups();
    renderGroupMap();
    Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());
  } else if (visibleGroupIds().length) clearGroupView();
});
activateTab(activeTab, false);

function mergeDevice(device) {
  if (device && device.uid) {
    installation.devices[device.uid] = device;
    if (device.editor && installation.editor) {
      installation.editor.engine_alive = Number(device.engine_alive || 0);
      installation.editor.status = device.engine_alive ? "running" : "engine closed";
    }
  }
  render();
}
const PATCH_PROBLEM_ORDER = ["failed", "timeout", "unanswered", "mismatch", "missing", "stale", "stale_unverified", "switching", "unknown", "current"];
function sortDevices(devices, seats) {
  const name = (d) => String(Identity.primary(d, installation) || d.uid);
  const seatOf = new Map(seats.filter((seat) => seat.bound).map((seat) => [seat.bound, seat.id]));
  const ipKey = (d) => (d.ip ? d.ip.split(".").map((part) => part.padStart(3, "0")).join(".") : "~");
  const missingLast = (value) => (value == null ? Infinity : value);
  const keys = {
    seat: (a, b) => missingLast(seatOf.get(a.uid)) - missingLast(seatOf.get(b.uid)),
    status: (a, b) => Number(b.online) - Number(a.online),
    // Strongest first: -42 dBm before -49 dBm; unreported last.
    signal: (a, b) => missingLast(a.rssi == null ? null : -a.rssi) - missingLast(b.rssi == null ? null : -b.rssi),
    ip: (a, b) => ipKey(a).localeCompare(ipKey(b)),
    patch: (a, b) => {
      const rank = (d) => {
        const index = PATCH_PROBLEM_ORDER.indexOf(d.patch_badge || "unknown");
        return index < 0 ? PATCH_PROBLEM_ORDER.indexOf("unknown") : index;
      };
      return rank(a) - rank(b);
    },
  };
  const primary = keys[deviceSort] || (() => 0);
  return [...devices].sort(
    (a, b) =>
      primary(a, b) ||
      name(a).localeCompare(name(b), undefined, { numeric: true, sensitivity: "base" }) ||
      String(a.uid).localeCompare(String(b.uid)),
  );
}
// Redraw a list that fleet traffic re-renders many times a second: skip a
// redraw that would change nothing, and give focus back to the same control
// (`key` names it inside `container`) without scrolling to it, since the
// operator may have scrolled away from it.
function redrawKeepingFocus(container, html, key) {
  if (container._drawnHtml === html && container.firstChild === container._drawnFirst) return;
  const active = container.contains(document.activeElement) ? document.activeElement : null;
  const target = active ? key(active) : null;
  container.innerHTML = html;
  container._drawnHtml = html;
  container._drawnFirst = container.firstChild;
  if (target) container.querySelector(target)?.focus({ preventScroll: true });
}
function render() {
  $("#project-bar-project").textContent = installation.project || "—";
  $("#project-bar-site").textContent = installation.current_site || "—";
  window.ProjectMenu?.render();
  $("#project-bar-patch").textContent = installation.fleet_patch?.name || "—";
  $("#project-bar-show").textContent = installation.current_show || "—";
  const devices = Object.values(installation.devices || {});
  const seats = Object.values(installation.seats || {}).sort((a, b) => a.id - b.id);
  const bound = new Set(seats.map((s) => s.bound).filter(Boolean));
  const physical = sortDevices(devices.filter((d) => !d.virtual), seats);
  const nameFilter = $("#device-name-filter");
  if (nameFilter.value !== deviceNameFilter) nameFilter.value = deviceNameFilter;
  nameFilter.oninput = () => { deviceNameFilter = nameFilter.value; render(); };
  const visible = physical.filter((device) => {
    if (!deviceMatchesFilter(device, seats.find(s => s.bound === device.uid), deviceNameFilter)) return false;
    if (deviceFilter === "online" || deviceFilter === "offline") return !!device.online === (deviceFilter === "online");
    if (deviceFilter === "bound" || deviceFilter === "unbound") return bound.has(device.uid) === (deviceFilter === "bound");
    return true;
  });
  // Every device message lands here. A seat name being typed in the list
  // holds the list as it is: a redraw replaced the input, so the edit and
  // its focus were lost on the next heartbeat (2026-12-19 scan).
  const assigned = $("#assigned");
  if (!(assigned.contains(document.activeElement) && document.activeElement.matches("input[data-seat-name]")))
    redrawKeepingFocus(assigned, seats.map(seatRow).join("") || '<p class="dim">No seats</p>', (active) =>
      active.matches(".seat-row[data-seat-id]") ? `.seat-row[data-seat-id="${CSS.escape(active.dataset.seatId)}"]` : null);
  const rosterFilter = $("#seat-roster-filter");
  if (rosterFilter && document.activeElement !== rosterFilter) rosterFilter.value = seatRosterFilter;
  const applyRosterFilter = () => {
    seatRosterFilter = rosterFilter?.value || "";
    const value = seatRosterFilter.trim().toLowerCase();
    let matches = 0;
    document.querySelectorAll("#assigned [data-seat-filter]").forEach((row) => {
      row.hidden = !!value && !row.dataset.seatFilter.startsWith(value);
      if (!row.hidden) matches++;
    });
    const empty = $("#seat-roster-filter-empty");
    if (empty) empty.hidden = !value || matches > 0;
  };
  if (rosterFilter) rosterFilter.oninput = applyRosterFilter;
  applyRosterFilter();
  redrawKeepingFocus(
    $("#device-roster"),
    visible
      .map((device) =>
        row(
          device,
          seats.find((seat) => seat.bound === device.uid),
        ),
      )
      .join("") || '<p class="dim">No matching devices</p>',
    (active) => (active.matches(".device-row[data-uid]") ? `.device-row[data-uid="${CSS.escape(active.dataset.uid)}"]` : null),
  );
  window.WifiNetworks?.status();
  document.querySelectorAll(".seat-row").forEach((el) => {
    el.onclick = (event) => {
      if (!event.target.closest("input")) {
        const id = Number(el.dataset.seatId);
        selectSeat(id, "list");
        if (event.detail === 2) Spatial.showOnMap(id);
      }
    };
    el.ondblclick = event => {
      if (!event.target.closest("input")) Spatial.showOnMap(Number(el.dataset.seatId));
    };
    const input = el.querySelector("[data-seat-name]");
    // A commit (Enter or blur) ends the edit, so the list held for it catches
    // up. The redraw cache is dropped too: a cleared "Seat N" draws as the
    // same markup, and the empty box would otherwise stay.
    input.onchange = () => {
      ws.send("update_seat", { id: Number(el.dataset.seatId), name: input.value });
      assigned._drawnHtml = null;
      input.blur();
    };
    input.onblur = () => render();
  });
  // The dot sits inside the row's button, so it stops the click before the
  // row selects; keyboard users have Identify in the device's Actions.
  document.querySelectorAll("#device-roster [data-identify-uid]").forEach(
    (dot) =>
      (dot.onclick = (event) => {
        event.stopPropagation();
        sendIdentify(dot.dataset.identifyUid);
      }),
  );
  document.querySelectorAll(".device-row:not(.seat-row)").forEach((el) => (el.onclick = () => select(el.dataset.uid)));
  $("#device-sort").value = deviceSort;
  $("#device-sort").onchange = (event) => {
    deviceSort = event.target.value;
    try {
      localStorage.setItem(DEVICE_SORT, deviceSort);
    } catch (_error) {
      /* private mode: the order just forgets */
    }
    render();
  };
  $("#seat-device-names").checked = Spatial.deviceNames;
  $("#seat-device-names").onchange = (event) => {
    Spatial.deviceNames = event.target.checked;
    render();
  };
  $("#device-filter").value = deviceFilter;
  $("#device-filter").onchange = (event) => {
    deviceFilter = event.target.value;
    render();
  };
  $("#forget-offline").onclick = () => {
    if (confirm("Forget all offline unbound devices from this runtime roster?")) ws.send("forget_offline_unbound", {});
  };
  $("#seat-add").onclick = () => {
    const id = nextFreeId();
    selectedSeat = id;
    selected = null;
    ws.send("add_seat", { id, name: `Seat ${id}`, positions: [] });
  };

  renderEditor();
  renderPatchesTab();
  renderAssets();
  renderAssetSend();
  renderGroups();
  renderGroupMap();
  Spatial.render(installation, selectedSeat, selectSeat, ws, groupView());
  renderRoom();
  renderHeader();
  renderSeatDetail();
  renderDeviceDetail();
}
function occupant(seat) {
  const devices = Object.values(installation.devices || {});
  return devices.find((d) => d.virtual && Number(d.seat_id) === Number(seat.id)) || installation.devices?.[seat.bound];
}
function reconcileSelection() {
  if (selectedSeat != null) {
    const seat = installation.seats?.[String(selectedSeat)] || installation.seats?.[selectedSeat];
    if (!seat) {
      selectedSeat = null;
      selected = null;
      return;
    }
    selected = occupant(seat)?.uid || null;
    return;
  }
  if (!selected || !installation.devices?.[selected]) {
    selected = null;
    return;
  }
  const seat = Object.values(installation.seats || {}).find((item) => item.bound === selected);
  if (seat) selectedSeat = seat.id;
}

const PATCH_BADGE_LABELS = {
  unset: "not set",
  unknown: "unknown / last seen",
  switching: "switching",
  unanswered: "unanswered",
  timeout: "switch timed out",
  failed: "switch failed",
  missing: "missing",
  mismatch: "mismatch",
  stale: "stale",
  stale_unverified: "stale (unverified)",
  current: "current",
};
const PATCH_BADGE_ORDER = [
  "current",
  "switching",
  "unanswered",
  "timeout",
  "failed",
  "missing",
  "mismatch",
  "stale",
  "stale_unverified",
  "unknown",
  "unset",
];
function patchBadge(value) {
  const badge = value || "unknown",
    label = PATCH_BADGE_LABELS[badge] || badge.replaceAll("_", " ");
  return `<span class="patch-badge patch-badge-${esc(badge)}" title="Fleet patch: ${esc(label)}">${esc(label)}</span>`;
}
function badgeTone(value) {
  return value && !["current", "unset"].includes(value) ? "patch-exception" : "";
}
// The summary's own words where the badge label would read oddly in a sentence.
const SUMMARY_LABELS = { unknown: "unknown", offline: "offline" };
function fleetPatchSummary() {
  const assigned = Object.values(installation.seats || {})
    .map(occupant)
    .filter(Boolean);
  // An offline target has no patch state to report, so the summary names it
  // "offline", as the Push targets list does, ahead of any badge it carries.
  const counts = new Map();
  assigned.forEach((device) => {
    const key = device.online ? device.patch_badge || "unknown" : "offline";
    counts.set(key, (counts.get(key) || 0) + 1);
  });
  const progress = [...PATCH_BADGE_ORDER, "offline"]
    .filter((key) => counts.has(key))
    .map((key) => `${counts.get(key)} ${SUMMARY_LABELS[key] || PATCH_BADGE_LABELS[key]}`)
    .join(" · ");
  const targets = `${assigned.length} assigned target${assigned.length === 1 ? "" : "s"}`;
  return installation.fleet_patch?.name ? `${targets}${progress ? ` · ${progress}` : ""}` : `No fleet patch set`;
}
function patchPushReason(d) {
  const reasons = [];
  if (!d.online) reasons.push("offline");
  if (d.virtual) reasons.push("simulated");
  if (d.revoking_assignment || !Object.values(installation.seats || {}).some((seat) => seat.bound === d.uid))
    reasons.push("unassigned");
  return reasons.join(" · ");
}
function contextualExecutionPatch() {
  const editor = installation.editor || {},
    sim = installation.simulation || {};
  if (editor.active && editor.patch) return editor.patch;
  if (activeTab === "patches" && editorPatchChoice) return editorPatchChoice;
  return sim.patch || installation.fleet_patch?.name || editorPatchChoice || null;
}

function setExecutionTarget(target) {
  if (target === "edit" && performanceActive()) return;
  const mode = installation.supervisor?.mode || "off";
  if (target === "off") {
    if (mode === "simulate") {
      if (!confirm("Stop Simulation and return audio control to the Live fleet?")) return;
      ws.send("set_simulation", { active: false, confirmed: true });
    } else if (mode === "edit") {
      if (!confirm("Stop Patch edit and return audio control to the Live fleet?")) return;
      ws.send("set_edit", { active: false, confirmed: true });
    }
    return;
  }
  if (target === "simulate") {
    if (mode === "simulate") return;
    const patch = contextualExecutionPatch();
    const question =
      mode === "edit"
        ? `Stop Patch edit and hear "${patch || "the selected patch"}" in Simulation?`
        : `Run "${patch || "the selected patch"}" in Simulation? Live fleet devices will not be driven.`;
    if (!confirm(question)) return;
    ws.send("set_simulation", { active: true, patch, confirmed: true });
    return;
  }
  if (target === "edit") {
    if (mode === "edit") {
      activateTab("patches");
      focusSelectedPatch();
      return;
    }
    const patch = contextualExecutionPatch();
    if (mode === "simulate") {
      if (!confirm(`Stop Simulation and edit "${patch || "the selected patch"}"?`)) return;
      ws.send("set_simulation", { active: false, confirmed: true });
      if (patch) ws.send("set_edit", { active: true, patch, confirmed: true });
    } else {
      if (patch) {
        if (!confirm(`Open "${patch}" in Patch edit? Live fleet devices will not be driven.`)) return;
        ws.send("set_edit", { active: true, patch, confirmed: true });
      }
    }
    activateTab("patches");
    focusSelectedPatch();
  }
}

function renderHeader() {
  const ds = Object.values(installation.devices || {}),
    online = ds.filter((d) => d.online).length;
  $("#online-count").textContent = `${online} / ${ds.length} online`;
  const hostVersion = $("#host-version");
  hostVersion.textContent = installation.host_version ? releaseShort(installation.host_version) : "—";
  hostVersion.title = installation.host_version
    ? `Dashboard host: ${releaseTitle(installation.host_version, installation.host_git_rev)}. Details in the Settings tab.`
    : "Dashboard host version";
  const mode = installation.supervisor?.mode || "off";
  const activePerformance = performanceActive();
  $("#performance-toggle").setAttribute("aria-checked", String(activePerformance));
  const physical = ds.filter((device) => !device.virtual);
  const pending = physical.filter(
    (device) => device.report?.performance !== activePerformance && (device.online || typeof device.report?.performance === "boolean"),
  ).length;
  const unknown = physical.some((device) => device.online && typeof device.report?.performance !== "boolean");
  const warning = $("#performance-warning");
  warning.hidden = pending === 0;
  warning.textContent = pending
    ? activePerformance && !unknown
      ? `⚠ ${pending} devices still in development`
      : `⚠ Performance · ${pending} / ${physical.length}`
    : "";
  document.querySelectorAll("[data-execution-target]").forEach((button) => {
    button.disabled = activePerformance && button.dataset.executionTarget === "edit";
    const active = button.dataset.executionTarget === mode;
    button.setAttribute("aria-pressed", active ? "true" : "false");
  });
  $("#mute-all").classList.toggle("active", muted);
  $("#mute-all").textContent = muted ? "MUTED — UNMUTE" : "MUTE ALL";
  if (document.activeElement !== $("#master")) $("#master").value = master;
  $("#master-out").value = Math.round(master * 100) + "%";
  const editorMaster = $("#editor-master");
  if (editorMaster && document.activeElement !== editorMaster) editorMaster.value = master;
  if (editorMaster?.previousElementSibling) editorMaster.previousElementSibling.value = Math.round(master * 100) + "%";
}
function select(uid) {
  selected = uid;
  const d = installation.devices[uid];
  selectedSeat = Object.values(installation.seats || {}).find((s) => s.bound === uid)?.id ?? d?.seat_id ?? null;
  if (!d.declared) ws.send("request_params", { uid });
  ws.send("request_patches", { uid });
  render();
}
let interacting = false;
document.addEventListener("pointerdown", (e) => {
  if (e.target.closest("#detail input, #detail select, #editor-panel input, #editor-panel select")) interacting = true;
});
document.addEventListener("pointerup", () => {
  interacting = false;
});

function actionLabel(verb) {
  if (verb === "updatebopos") return "Update bopOS";
  const words = verb.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
function fingerprintTail(value) {
  return typeof value === "string" && value ? `…${value.slice(-10)}` : null;
}
// The release as people read it (Bob, 2026-11-12): the build hash drops off,
// "1.0.0+dev.12.gabc1234" reads "1.0.0+dev.12"; "1.0.0" and "unknown" stay.
// The full string and the hash stay in tooltips.
function releaseShort(version) {
  return String(version || "").replace(/\.g[0-9a-f]{7,}$/, "");
}

function releaseTitle(full, hash) {
  return `bopOS ${full}${hash ? ` (git ${hash})` : ""}`;
}

// A node's version for a roster row or detail line: its short release from
// /os/report when it sends one (contract 1.26), the full string and hash on
// hover. A node that predates `release` shows its hash instead, set apart
// (`unreported`, italic, "git " prefix) so it cannot read as a release.
// `heartbeatHash` backs up a report that has not arrived yet.
function nodeVersionMarkup(report, heartbeatHash) {
  const full = typeof report?.release === "string" ? report.release : "";
  const hash = report?.git_rev || heartbeatHash || "";
  if (full) {
    return `<span class="bopos-version" title="${esc(releaseTitle(full, hash))}">${esc(releaseShort(full))}</span>`;
  }
  const title = hash ? `Release not reported by this node (git ${hash})` : "Release not reported by this node";
  return `<span class="bopos-version unreported" title="${esc(title)}">${hash ? esc(`git ${hash}`) : "—"}</span>`;
}

function copyIdentity(value, fallback = "unknown") {
  const tail = fingerprintTail(value);
  if (!tail) return `<code>${esc(fallback)}</code>`;
  return [
    `<button type="button" class="identity-copy" data-copy-identity="${
      esc(value)
      }" title="${
      esc(value)
      }" aria-label="Copy full identity ${
      esc(value)
      }"><code>${
      esc(tail)
      }</code>`,
    `<span class="copy-feedback" aria-live="polite"></span>`,
    `</button>`,
  ].join("");
}
function report(r) {
  if (!r) return '<p class="dim">No report loaded.</p>';
  const keys = [
    "hostname",
    "engine",
    "patch",
    "git_rev",
    "release",
    "provision",
    "uptime",
    "has_i2c",
    "has_wifi",
    "audio_channels",
    "screen",
    "update_model",
    "contract_version",
    "device_enabled",
    "mute_all",
    "output_enabled",
  ];
  const shown = (k) => k === "uptime" ? human(r[k])
    : k === "provision" ? (r[k] ? `${esc(r[k].installed)} installed · ${esc(r[k].required)} required` : "—")
    : esc(r[k]);
  return `<dl>${keys.map((k) => `<dt>${k}</dt><dd>${shown(k)}</dd>`).join("")}</dl>`;
}
function human(seconds) {
  seconds = Number(seconds) || 0;
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m ${seconds % 60}s`;
}
function ago(epoch) {
  // `epoch` is a host timestamp, so measure it against host time (ws.js
  // HostClock), not the browser's clock, which may differ from the host's.
  const s = Math.max(0, Math.round((window.HostClock?.now() ?? Date.now()) / 1000 - Number(epoch)));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
}
$("#mute-all").onclick = () => {
  muted = !muted;
  installation.muted = muted;
  ws.send("mute_all", { value: muted ? 1 : 0 });
  render();
};
{
  const input = $("#master");
  let last = 0,
    timer;
  const send = () => {
    master = Number(input.value);
    ws.send("set_master", { value: master });
    renderHeader();
  };
  input.oninput = () => {
    const now = performance.now();
    if (now - last >= 33) {
      last = now;
      send();
    } else {
      clearTimeout(timer);
      timer = setTimeout(send, 33 - (now - last));
    }
  };
  input.onchange = send;
  input.onpointerup = send;
}
document.querySelectorAll("[data-all]").forEach(
  (b) =>
    (b.onclick = () => {
      const verb = b.dataset.all;
      if (!confirm(`${actionLabel(verb)} all physical devices?`)) return;
      ws.send("action", { uid: "all", verb });
    }),
);
document
  .querySelectorAll("[data-execution-target]")
  .forEach((button) => (button.onclick = () => setExecutionTarget(button.dataset.executionTarget)));

// The header can wrap without letting sticky tabs or viewport-height Control
// columns cover it. This measures shell chrome only; card layout stays its own.
const appHeader = document.querySelector("body > header");
new ResizeObserver(() => {
  const root = document.documentElement;
  const style = getComputedStyle(appHeader);
  const audioHeight = document.getElementById("global-controls").getBoundingClientRect().height;
  root.style.setProperty("--app-header-height", `${appHeader.getBoundingClientRect().height}px`);
  root.style.setProperty("--audio-pin", `${audioHeight + parseFloat(style.paddingTop)
    + parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth)}px`);
}).observe(appHeader);
