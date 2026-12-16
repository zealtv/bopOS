// Case-insensitive subsequence matching permits partial names and initials.
function deviceMatchesFilter(d, seat, query) {
  const needle = query.toLowerCase().replace(/\s+/g, "");
  return [Identity.primary(d, installation), d.hostname || "", seat ? String(seat.id) : ""]
    .some(value => {
      let index = 0;
      for (const char of String(value).toLowerCase()) if (char === needle[index]) index++;
      return index === needle.length;
    });
}

function forgetDevice(d) {
  const seat = Object.values(installation.seats || {}).find(item => item.bound === d.uid);
  const entry = installation.device_registry?.[d.uid] || {};
  const loss = entry.source === "custom" ? " Its custom alias will be deleted." : "";
  const unassign = seat ? ` This will unassign ${seat.name || `Seat ${seat.id}`} (Seat ${seat.id}), leaving it empty.` : "";
  if (confirm(`Forget ${Identity.primary(d, installation)}?${unassign}${loss}`)) ws.send("forget_device", {uid: d.uid});
}

// Physical device roster, diagnostics, administration and live controls.
function row(d, seat) {
  const status = d.online ? (Number(d.engine_alive) === 0 ? "crashed" : "online") : "offline";
  const assignment = d.revoking_assignment ? "clearing assignment" : seat ? seat.name || `Seat ${seat.id}` : "unbound";
  const problems = deviceProblems(d);
  const classes = `${d.uid === selected ? "selected" : ""} ${problems.length ? "device-exception-row" : ""}`;
  return deviceRosterButton({ classes, d, seat, status, assignment, problems });
}

// A differing release is meaningful only against a clear fleet majority.
// Unreported releases and a tied/mixed fleet supply no baseline.
function fleetRelease() {
  const releases = Object.values(installation.devices || {}).filter(d => !d.virtual)
    .map(d => d.report?.release).filter(v => v && v !== "unknown").map(releaseShort);
  const counts = new Map();
  releases.forEach(v => counts.set(v, (counts.get(v) || 0) + 1));
  return [...counts].find(([, n]) => n >= 2 && n > releases.length / 2)?.[0] || "";
}

function deviceProblems(d) {
  const problems = [];
  const add = (key, label, text) => problems.push({ key, label, text });
  if (!d.online) add("offline", "offline", "Offline: this device is no longer sending heartbeats.");
  if (Number(d.engine_alive) === 0) add("engine", "engine stopped", "Engine stopped: the last heartbeat reported no running audio engine.");
  const badge = d.patch_badge || "unknown";
  if (["failed", "timeout", "unanswered", "missing", "mismatch", "stale"].includes(badge)) {
    add("patch", PATCH_BADGE_LABELS[badge], `Fleet patch: ${PATCH_BADGE_LABELS[badge]}.${d.patch_switch?.reason ? ` ${d.patch_switch.reason}` : ""}`);
  }
  if (d.device_enabled === false) add("disabled", "disabled", "Device disabled: output is disabled for this device.");
  const wifi = d.wifi_sync;
  if (d.report?.wifi && ["no Wi-Fi", "differs", "needs passphrase", "error"].includes(wifi)) {
    add("wifi", wifi === "differs" ? "Wi-Fi differs" : wifi, `Wi-Fi list: ${wifi}. Compared with the dashboard's saved network list.`);
  } else if (wifi === "kept old network") {
    add("wifi", "Wi-Fi kept old network", "Wi-Fi list: kept old network. The device still has its old profile for the network it was on. Check the passphrase, then send the list again.");
  } else if (wifi === "no report") {
    add("wifi", "Wi-Fi no report", "Wi-Fi list: no report. The device hasn't reported since the list moved it to a new profile for the network it was on.");
  }
  const baseline = fleetRelease(), release = d.report?.release;
  if (baseline && release && release !== "unknown" && releaseShort(release) !== baseline) {
    add("release", "release differs", `Release differs: ${releaseShort(release)}; fleet majority ${baseline}.`);
  }
  // Newer bopOS against older root-installed pieces (contract 1.27): a hand
  // pull, say. A node that doesn't report its levels shows nothing here.
  if (provisionBehind(d)) {
    const {installed, required} = d.report.provision;
    add("provision", "needs bopos update",
      `Needs bopos update: run it on this device. Its setup is at level ${installed}; its bopOS needs level ${required}.`);
  }
  return problems;
}

function provisionBehind(d) {
  const p = d.report?.provision;
  return Number.isInteger(p?.installed) && Number.isInteger(p?.required) && p.installed < p.required;
}

function deviceRosterTip(d, seat, problems) {
  const full = d.report?.release;
  const hash = d.report?.git_rev || d.version || "";
  const version = full ? releaseTitle(full, hash) : `Release not reported by this node${hash ? ` (git ${hash})` : ""}`;
  return [Identity.primary(d, installation),
    ...problems.map(p => p.text),
    `Seat: ${d.revoking_assignment ? "clearing assignment" : seat ? `${seat.name || `Seat ${seat.id}`} · ID ${seat.id}` : "unbound"}.`,
    version,
    `Signal: ${rssiPresentation(d.rssi).text}.`,
    `Wi-Fi list: ${d.report?.wifi ? d.wifi_sync || "unreported" : "unreported"}.`,
    `${deviceEnabledPresentation(d).label}.`,
    `Fleet patch: ${PATCH_BADGE_LABELS[d.patch_badge || "unknown"] || d.patch_badge}.`,
    `Last seen: ${d.last_seen ? ago(d.last_seen) : "Not seen this session"}.`,
  ].join("\n");
}

function deviceEnabledPresentation(d) {
  const desired = d.device_enabled !== false;
  const status = String(d.enabled_status || "").toLowerCase();
  const unsettled = status && status !== "current" && status !== "confirmed";
  const state = desired ? "Device enabled" : "Device disabled";
  const suffix = unsettled ? ` · ${status}` : "";
  return { desired, status, label: state + suffix, terse: (desired ? "enabled" : "disabled") + suffix };
}

function deviceEnabledIndicator(d) {
  const enabled = deviceEnabledPresentation(d);
  const slash = enabled.desired ? "" : '<path d="M3 3l18 18"></path>';
  return deviceEnabledMarkup(enabled, slash);
}

// Why Update patch is disabled, as one sentence per reason in the family
// "<State> — <consequence>" (the Seat-card event gate and Device control use it too).
const PATCH_UPDATE_NOTES = {
  offline: "Offline — the patch can't be updated until this device is back.",
  simulated: "Simulated device — only physical devices receive a patch update.",
  unassigned: "Unbound — bind this device to a Seat before updating its patch.",
};
function patchUpdateNote(reason) {
  if (!reason) return "";
  if (reason === "No fleet patch set") return "No fleet patch set — set one before updating this device's patch.";
  return reason.split(" · ").map(key => PATCH_UPDATE_NOTES[key] || key).join(" ");
}

function patchDiagnostics(d) {
  const installed = Array.isArray(d.patches) ? d.patches : [];
  const active = installed.find((patch) => patch.active) || installed.find((patch) => patch.name === d.report?.patch);
  const desired = installation.fleet_patch || {};
  const fetchPhase = desired.name ? (d.fetch || {})[`patch:${desired.name}`] : null;
  const rows = installed.map((patch) => installedPatchRow(patch)).join("");
  const reason = patchPushReason(d) || (!desired.name ? "No fleet patch set" : "");
  const reasonText = patchUpdateNote(reason);
  const switchAttempt = d.patch_switch || {};
  return [
    `<section id="patch-diagnostics">`,
    `<div class="section-head"><h2>Patch diagnostics</h2>${patchBadge(d.patch_badge)}</div>`,
    `<p class="dim">${esc(devicePatchSentence(d))}`,
    d.patch_badge === "unanswered"
      ? (d.patch_switch?.status === "unanswered"
        ? " No switch acknowledgement received. Use Update patch to retry."
        : " No fetch acknowledgement received. Use Update patch to retry.")
      : "",
    d.patch_badge === "switching" && fetchPhase === "sent" ? " Waiting for fetch acknowledgement." : "",
    `</p>`,
    `<dl>`,
    `<dt>Desired patch</dt>`,
    `<dd>${esc(desired.name || "not set")}</dd>`,
    `<dt>Desired fingerprint</dt>`,
    `<dd>${copyIdentity(desired.fingerprint, "—")}</dd>`,
    `<dt>Reported content identity</dt>`,
    `<dd>${copyIdentity(active?.fingerprint, "unreported")}</dd>`,
    `<dt>Observed active patch</dt>`,
    `<dd>${esc(active?.name ?? d.report?.patch ?? "—")}</dd>`,
    `<dt>Switch attempt</dt>`,
    `<dd>${esc(switchAttempt.status || "none")}${switchAttempt.reason ? ` · ${esc(switchAttempt.reason)}` : ""}</dd>`,
    `<dt>Fetch phase</dt>`,
    `<dd>${esc(fetchPhase || "none")}</dd>`,
    `<dt>Manifest / framework git</dt>`,
    `<dd>${esc(active?.manifest ? "valid manifest" : "invalid or unreported manifest")} · ${boposVersion(d.report, d.version)}</dd>`,
    `</dl>`,
    `<h3>Installed patches</h3>`,
    `<div class="patch-table-wrap">`,
    `<table class="patch-table">`,
    `<thead>`,
    `<tr>`,
    `<th>Patch</th>`,
    `<th>State</th>`,
    `<th>Manifest</th>`,
    `<th>Fingerprint / content identity</th>`,
    `</tr>`,
    `</thead>`,
    `<tbody>${rows || '<tr><td colspan="4">No patch listing reported.</td></tr>'}</tbody>`,
    `</table>`,
    `</div><div class="actions patch-remediation"><button id="fleet-patch-retry" ${reason || performanceActive() ? "disabled" : ""}>Update patch</button></div>`,
    reason ? `<p class="dim patch-target-note">${esc(reasonText)}</p>` : "",
    `</section>`,
  ].join("");
}
function bindPatchDiagnostics(d) {
  const retry = $("#fleet-patch-retry");
  if (retry) retry.onclick = () => {
    const current = installation.devices?.[d.uid];
    if (!current || patchPushReason(current) || !installation.fleet_patch?.name || performanceActive()) return;
    if (confirm(`Update patch on ${Identity.primary(current, installation)}? This may restart its audio engine.`))
      ws.send("retry_fleet_patch", { uid: current.uid });
  };
}

function audioConfigEqual(left, right) {
  return ["card", "mixer_control", "sample_rate", "period_size", "nperiods"].every(
    (key) => (left?.[key] ?? null) === (right?.[key] ?? null),
  );
}

function audioSection(d) {
  const audio = d.report?.audio;
  if (!audio || !audio.configured)
    return [
      `<section id="device-audio">`,
      `<div class="section-head">`,
      `<div><h2>Audio</h2>`,
      `<p class="dim">Refresh the report to load audio settings and detected cards.</p>`,
      `</div>`,
      `</div>`,
      `</section>`,
    ].join("");
  const configured = audio.configured,
    active = audio.active,
    cards = Array.isArray(audio.cards) ? audio.cards : [];
  const available = cards.some((card) => card.id === configured.card);
  const cardOptions = [
    ...(!available ? [`<option value="${esc(configured.card)}" selected disabled>${esc(configured.card)} — unavailable</option>`] : []),
    ...cards.map(
      (card) =>
        `<option value="${esc(card.id)}" ${card.id === configured.card ? "selected" : ""}>${esc(card.label || card.id)} · ${esc(card.id)}</option>`,
    ),
  ].join("");
  const rates = [22050, 32000, 44100, 48000, 88200, 96000];
  const periods = [64, 128, 256, 512, 1024, 2048];
  const latency =
    Math.round(((Number(configured.period_size) * Number(configured.nperiods)) / Number(configured.sample_rate)) * 10000) / 10;
  const mismatch = active && !audioConfigEqual(configured, active);
  const receipt = d.audio_apply;
  const feedback =
    receipt?.phase === "applied"
      ? "Applied; audio engine restarted."
      : receipt?.phase === "rolled-back"
        ? "Could not start requested settings; restored the previous configuration."
        : receipt?.phase === "rollback-failed"
          ? "Audio recovery failed; inspect the node before use."
          : receipt?.phase === "invalid"
            ? "The node rejected those audio settings."
            : receipt?.phase === "timeout"
              ? "Audio apply timed out; refreshing observed state."
              : audio.status === "applying"
                ? "Applying settings and restarting audio…"
                : audio.error || "";
  return [
    `<section id="device-audio" data-audio-status="${esc(audio.status || "unknown")}">
    <div class="section-head">`,
    `<div><h2>Audio</h2>`,
    `<p class="dim">${
      active ? `${
      esc(active.card)
      } · ${
      esc(active.sample_rate)
      } Hz · ${
      esc(active.period_size)
      } frames × ${
      esc(active.nperiods)
      }` : "No active JACK configuration reported"
      }${
      mismatch ? " · saved settings differ" : ""
      }</p>`,
    `</div>`,
    `<span class="audio-state">${esc(audio.status || "unknown")}</span>`,
    `</div>
    <div class="audio-config-grid">
      <label>sound card<select id="audio-card" ${
        d.online && cards.length ? "" : "disabled"
        }>${
        cardOptions || "<option disabled>No playback cards detected</option>"
        }</select>`,
    `</label>
      <label>sample rate<select id="audio-rate" ${d.online ? "" : "disabled"}>${rates
        .map((value) => `<option value="${value}" ${value === Number(configured.sample_rate) ? "selected" : ""}>${value} Hz</option>`)
        .join("")}</select>`,
    `</label>
      <label>buffer size<select id="audio-period" ${d.online ? "" : "disabled"}>${periods
        .map((value) => `<option value="${value}" ${value === Number(configured.period_size) ? "selected" : ""}>${value} frames</option>`)
        .join("")}</select>`,
    `</label>
      <label>periods<select id="audio-nperiods" ${d.online ? "" : "disabled"}>${[2, 3]
        .map((value) => `<option value="${value}" ${value === Number(configured.nperiods) ? "selected" : ""}>${value}</option>`)
        .join("")}</select>`,
    `</label>
    </div>
    <p class="dim audio-buffering">Approximate device buffering: <span id="audio-latency">${latency} ms</span>. End-to-end latency may be higher.</p>
    <div class="audio-apply-row">`,
    `<button id="audio-apply" ${!d.online || !available || audio.status === "applying" ? "disabled" : ""}>Save &amp; restart audio engine</button>`,
    `<output id="audio-feedback" class="${receipt?.status === "err" ? "error" : ""}" aria-live="polite">${esc(feedback)}</output>`,
    `</div>
  </section>`,
  ].join("");
}

function logSection(d) {
  const log = d.report?.log;
  if (!log || !log.destination)
    return [
      `<section id="device-log">`,
      `<div class="section-head">`,
      `<div><h2>Logging</h2>`,
      `<p class="dim">Refresh the report to load the log destination.</p>`,
      `</div>`,
      `</div>`,
      `</section>`,
    ].join("");
  const destination = log.destination,
    effective = log.effective,
    usbPresent = !!log.usb_present;
  if (logDestinationDrafts.get(d.uid) === destination) logDestinationDrafts.delete(d.uid);
  const choice = logDestinationDrafts.get(d.uid) ?? destination;
  const fellBack = destination === "usb" && effective === "internal";
  const receipt = d.log_apply;
  const feedback =
    receipt?.phase === "applied"
      ? fellBack
        ? "Saved — USB not mounted, logging to internal storage."
        : "Saved log destination."
      : receipt?.phase === "invalid"
        ? "The node rejected that log destination."
        : receipt?.phase === "timeout"
          ? "Log destination apply timed out; refreshing observed state."
          : receipt?.status === "pending"
            ? "Saving log destination…"
            : fellBack
              ? "USB selected but no stick is mounted — logging to internal storage."
              : "";
  const sub =
    effective === "ram"
      ? "Performance"
      : `Writing to ${
        effective === "usb" ? "USB stick" : "internal storage"
        }${
        fellBack ? " (USB not mounted)" : ""
        } · USB ${
        usbPresent ? "present" : "absent"
        }`;
  const opt = (value, label) => `<option value="${value}" ${value === choice ? "selected" : ""}>${label}</option>`;
  return [
    `<section id="device-log" data-log-effective="${esc(effective || "internal")}" data-log-usb="${usbPresent ? "1" : "0"}">
    <div class="section-head">`,
    `<div><h2>Logging</h2>`,
    `<p class="dim">${esc(sub)}</p>`,
    `</div>`,
    `<span class="log-state">${esc(effective || "internal")}</span>`,
    `</div>
    <div class="log-config-row">
      <label>destination<select id="log-destination" ${
        d.online ? "" : "disabled"
        }>${
        opt("internal", "Internal storage (SD card)")
        }${
        opt("usb", "USB stick")
        }</select>`,
    `</label>
      <button id="log-apply" ${!d.online || choice === destination ? "disabled" : ""}>Save log destination</button>
      <output id="log-feedback" class="${receipt?.status === "err" ? "error" : ""}" aria-live="polite">${esc(feedback)}</output>
    </div>`,
    `</section>`,
  ].join("");
}

// The Device tab renders the same live controls the Control tab does, through
// the shared component (37/07). Only the scope and the send differ: a device
// write targets one device, resolved node-side to its seat selector.
const deviceSurface = window.ControlSurface.create({
  getState: () => installation,
  deviceForSeat: (seat) => (seat?.bound ? installation.devices?.[seat.bound] : null),
  deviceForScope: (uid) => installation.devices?.[uid],
  send: ({ scope, id, name, value }) => ws.send("set_live_param", { scope, id, name, value }),
  // Returns the lead so the panel's fire button can sweep for exactly as long
  // as the event is actually scheduled for (04-event-fire-affordance).
  sendEvent: ({ scope, id, identity, elements }) => {
    const selector = scope === "all" ? "all" : scope === "group" ? `g${id}` : String(id);
    const leadMs = Math.min(10000, Math.max(0, Number(installation.event_lead_ms ?? 500) || 0));
    ws.send("fire_event", { selector, identity, elements, lead_ms: leadMs });
    return leadMs;
  },
  sendAutomation: ({ scope, id, name, args }) => ws.send("set_live_automation", { scope, id, name, args }),
  requestRender: () => renderDeviceDetail(),
});

const DEVICE_CONTROL_OPEN = "bopos.device-control-open";
function deviceControlOpen() {
  // Collapsed by default (Bob, 2026-07-25); the choice is remembered.
  try {
    return Fold.isOpen("device.control", { open: localStorage.getItem(DEVICE_CONTROL_OPEN) === "1" });
  } catch (_error) {
    return false;
  }
}

function deviceLiveSchema() {
  const schema = installation.live_controls;
  if (!schema || !Array.isArray(schema.declarations)) return null;
  // Event declarations travel beside the params (they are not `/p/*` values)
  // and are folded back in here, at the surface that renders rows — so nothing
  // else that reads `declarations` ever sees them.
  const items = Array.isArray(schema.controls) ? schema.controls
    : [...schema.declarations, ...(Array.isArray(schema.events) ? schema.events : [])];
  return { patch: schema.patch, declarations: items.map((item) => ({ ...item, path: item.path || [] })) };
}

function deviceControlSection(d) {
  const seat = Object.values(installation.seats || {}).find((item) => item.bound === d.uid);
  const schema = deviceLiveSchema();
  const declarations = schema?.declarations || [];
  const live = !!d.online && Number(d.engine_alive) !== 0;
  const open = deviceControlOpen();
  // Offline shows last known values, disabled — never hidden (Bob, 2026-07-25).
  const disabled = !seat || !live;
  const why = !seat
    ? "Unbound device — showing patch defaults. Live control targets content by Seat, " + "so bind this device to a Seat first."
    : !live
      ? (d.online ? "Audio engine stopped — showing the last known values." : "Offline — showing the last known values.")
      : "";
  const body = !declarations.length
    ? '<p class="dim">This patch declares no parameters.</p>'
    : `<div class="promoted-controls">${deviceSurface.tree("device", d.uid, seat ? [seat] : [], declarations, disabled)}</div>`;
  const source = schema?.patch ? `<p class="dim">${esc(schema.patch)} · fleet patch</p>` : "";
  return deviceDetailFold({
    id: "device.control", title: "Device control", summary: schema?.patch ? `${schema.patch} · fleet patch` : "This patch declares no parameters.",
    open,
    markup: `<section id="device-control" class="device-control${disabled ? " disabled" : ""}">
      ${source}<div id="device-control-body" ${open ? "" : "hidden"}>${why ? `<p class="dim">${esc(why)}</p>` : ""}${body}</div>
    </section>`,
  });
}

// Reuse the existing content and its hooks, promoting the section itself to a
// shared fold card. There is no extra nested card or second copy of a control.
function deviceDetailFold({ id, title, summary, fault = "", markup, problem = false, open = false }) {
  const template = document.createElement("template");
  template.innerHTML = markup;
  const section = template.content.firstElementChild;
  const heading = section.querySelector("h2");
  const headingId = heading?.id;
  heading?.remove();
  const head = section.querySelector(".section-head");
  if (head && !head.textContent.trim() && !head.querySelector("button")) head.remove();
  template.innerHTML = Fold.html({id, title, summary, fault, body: section.innerHTML, problem, open, card: true});
  const fold = template.content.firstElementChild;
  for (const attr of section.attributes) {
    if (attr.name === "class") fold.classList.add(...section.classList);
    else fold.setAttribute(attr.name, attr.value);
  }
  fold.querySelector(":scope > summary").classList.add("fold-head-wrap");
  if (headingId) fold.querySelector(".fold-title").id = headingId;
  if (id === "device.control") {
    const toggle = fold.querySelector(":scope > summary");
    toggle.id = "device-control-toggle";
    toggle.setAttribute("aria-controls", "device-control-body");
    toggle.setAttribute("aria-expanded", String(fold.open));
    fold.querySelector("#device-control-body").hidden = !fold.open;
  }
  return fold.outerHTML;
}

function devicePatchSentence(d) {
  const name = d.patches?.find(p => p.active)?.name || d.report?.patch;
  const state = PATCH_BADGE_LABELS[d.patch_badge || "unknown"] || d.patch_badge;
  if (d.patch_badge === "current" && d.online && Number(d.engine_alive) !== 0) return `Running ${name || installation.fleet_patch?.name || "—"}, matches the fleet patch.`;
  return `${name || "Patch unreported"} · ${state}${d.patch_switch?.reason ? ` · ${d.patch_switch.reason}` : ""}`;
}

function deviceFoldStates(d, seat) {
  const problems = deviceProblems(d);
  const has = key => problems.some(p => p.key === key);
  const audio = d.report?.audio, config = audio?.active || audio?.configured;
  const log = d.report?.log;
  const identityFaults = [has("wifi") && `Wi-Fi list ${d.wifi_sync}`, has("release") && "Release differs",
    has("provision") && "Needs bopos update",
    d.hostname_status === "err" && "Hostname error", d.rev?.status === "err" && "Update bopOS failed"].filter(Boolean);
  const audioFaults = [d.audio_apply?.status === "err" && "Audio settings apply failed",
    audio?.error || (["error", "failed"].includes(audio?.status) && `Audio ${audio.status}`),
    audio?.configured && Array.isArray(audio.cards) && !audio.cards.some(card => card.id === audio.configured.card) && "Sound card unavailable",
    audio?.active && !audioConfigEqual(audio.configured, audio.active) && "Saved settings not active"].filter(Boolean);
  const logFaults = [log?.destination === "usb" && log.effective === "internal" && "USB not mounted",
    d.log_apply?.status === "err" && "Log destination apply failed"].filter(Boolean);
  const state = (summary, faults = []) => ({summary, fault: faults.join(" · "), problem: faults.length > 0});
  return {
    identity: state(`${d.hostname || "—"} · ${d.ip || "—"}${has("wifi") ? "" : ` · Wi-Fi list ${d.report?.wifi ? d.wifi_sync || "unreported" : "unreported"}`}`, identityFaults),
    assignment: state(seat ? `${seat.name || `Seat ${seat.id}`} · ID ${seat.id}` : "unbound", d.revoking_assignment ? ["Clearing a stale node assignment"] : []),
    patch: state(has("patch") ? `${d.report?.patch || "Patch unreported"}${d.patch_switch?.reason ? ` · ${d.patch_switch.reason}` : ""}` : devicePatchSentence(d),
      has("patch") ? [PATCH_BADGE_LABELS[d.patch_badge] || d.patch_badge] : []),
    control: state(installation.live_controls?.patch ? `${installation.live_controls.patch} · fleet patch` : "This patch declares no parameters."),
    audio: state(config ? `${config.sample_rate} Hz · ${config.period_size} frames × ${config.nperiods}` : "Audio settings unreported", audioFaults),
    logging: state(log?.effective === "ram" ? "Performance" : log?.effective === "usb" ? "Writing to USB stick" : log?.effective === "internal" ? "Writing to internal storage" : "Log destination unreported", logFaults),
    assets: state(!Array.isArray(d.assets) ? "Inventory not yet reported" : `${d.assets.length} installed slot${d.assets.length === 1 ? "" : "s"}`),
    report: state(d.report ? `${Object.keys(d.report).length} reported fields` : "Report unreported"),
  };
}

// Update fault rows without replacing editable controls during the input guard.
function updateDeviceFaultRows(d, states) {
  const root = $("#detail");
  root.querySelectorAll("[data-device-warning]").forEach(el => el.remove());
  root.querySelectorAll(".device-fault-row").forEach(el => el.classList.remove("device-fault-row"));
  const mark = (selector, phrase = "") => {
    const row = root.querySelector(selector);
    if (!row) return;
    row.classList.add("device-fault-row");
    const prefix = document.createElement("span");
    prefix.dataset.deviceWarning = "";
    prefix.textContent = `⚠ ${phrase ? phrase + " · " : ""}`;
    row.prepend(prefix);
  };
  if (deviceProblems(d).some(p => p.key === "wifi")) mark("[data-wifi-sync]");
  const versionKeys = deviceProblems(d).map(p => p.key).filter(key => key === "release" || key === "provision");
  if (versionKeys.length) mark('[data-device-fact="version"]', versionKeys.includes("provision") ? "Needs bopos update" : "");
  if (d.hostname_status === "err") mark("#device-hostname-value", "Hostname error");
  if (d.rev?.status === "err") mark('[data-device-fact="converged"]');
  if (states.assignment.problem) mark("#device-binding p");
  if (states.patch.problem) mark("#patch-diagnostics > .fold-body > p");
  if (states.audio.problem) mark("#device-audio .section-head p", states.audio.fault);
  if (states.logging.problem) mark("#device-log .section-head p", states.logging.fault);
}

function deviceIOFold(d) {
  const markup = DeviceIO.section(d);
  const template = document.createElement("template");
  template.innerHTML = markup;
  const root = template.content;
  const summary = root.querySelector("[data-io-bus-status]").textContent;
  const count = root.querySelectorAll("[data-io-module]").length;
  const faults = [d.io_error?.error, ...Object.values(d.io_reinit || {}).filter(r => r.status === "err" || r.error).map(r => r.error || "Re-init failed"),
    ...root.querySelectorAll(".device-io-state:has(.device-io-warning), .device-io-feedback, .device-io-reason:has(.device-io-warning)")].filter(Boolean).map(value => typeof value === "string" ? value : value.textContent.replace("⚠", "").trim()).filter(Boolean);
  return deviceDetailFold({id: "device.io", title: "IO", fault: [...new Set(faults)].join(" · "), summary: `${summary} · ${count} module${count === 1 ? "" : "s"}`, markup,
    problem: !!root.querySelector(".device-io-warning") || Object.values(d.io_reinit || {}).some(receipt => receipt.status === "err" || receipt.error)});
}

function deviceDetailFocusTarget(active) {
  if (!$("#detail").contains(active)) return null;
  if (active.id) return `#${CSS.escape(active.id)}`;
  const fold = active.closest("details[data-fold]");
  if (active.matches("summary.fold-head") && fold) return `[data-fold="${CSS.escape(fold.dataset.fold)}"] > summary`;
  const attrs = [...active.attributes].filter(a => a.name.startsWith("data-") && a.name !== "data-tip");
  if (attrs.length) return active.localName + attrs.map(a => `[${a.name}="${CSS.escape(a.value)}"]`).join("");
  return null;
}

function renderDeviceDetail() {
  const d = installation.devices?.[selected];
  if (!d || d.virtual) {
    $("#detail").innerHTML = '<section><p class="dim">Select a physical device.</p></section>';
    return;
  }
  const active = document.activeElement;
  const focusTarget = deviceDetailFocusTarget(active);
  if ($("#detail").contains(active) && active.matches("input,select")) {
    updateDeviceEnabledControls(d);
    updateDeviceHostnameControls(d);
    const seat = Object.values(installation.seats || {}).find(item => item.bound === d.uid);
    const states = deviceFoldStates(d, seat);
    for (const [key, state] of Object.entries(states)) Fold.set(`device.${key}`, state);
    updateDeviceFaultRows(d, states);
    updateDevicePatchSummary(d, states.patch);
    DeviceIO.update($("#detail"), d, (kind, data) => ws.send(kind, data), deviceIOFold);
    if (focusTarget) $("#detail").querySelector(focusTarget)?.focus({preventScroll: true});
    return;
  }
  const seat = Object.values(installation.seats || {}).find((item) => item.bound === d.uid);
  const emptySeats = Object.values(installation.seats || {})
    .filter((item) => !item.bound)
    .sort((a, b) => a.id - b.id);
  const assignOptions = emptySeats
    .map((item) => `<option value="${item.id}">${esc(item.name || `Seat ${item.id}`)} · ID ${item.id}</option>`)
    .join("");
  const health = !d.online ? "Offline" : Number(d.engine_alive) === 0 ? "Engine stopped" : "Healthy";
  const displayAlias = Identity.primary(d, installation);
  const hostnameTarget = displayAlias.trim().toLowerCase().replace(/\s+/g, "-");
  const hostnamePending = d.hostname_status === "pending";
  const hostnameCurrent = String(d.hostname || "").toLowerCase() === hostnameTarget;
  const hostnameActionLabel = hostnamePending
    ? "Setting…"
    : hostnameCurrent
      ? "Hostname set"
      : d.hostname_status === "err"
        ? "Retry hostname"
        : "Set hostname";
  const enabled = deviceEnabledPresentation(d);
  // Wi-Fi RSSI is useful only with a coarse reading of what the number means.
  // These thresholds deliberately describe installation reliability rather
  // than theoretical link viability: -60 dBm or better is good, -61..-75 is
  // marginal, and below -75 is poor. Wired/absent reports stay neutral.
  const rssi = rssiPresentation(d.rssi);
  const rssiMarkup = `<span class="device-rssi" data-rssi-health="${rssi.health}">${rssi.health === "poor" ? "⚠ " : ""}${esc(rssi.text)}</span>`;
  const binding = d.revoking_assignment
    ? '<section id="device-binding"><h2>Assignment</h2><p class="dim">Clearing a stale ' +
      "node assignment. This device cannot be rebound until it acknowledges ID " +
      "-1.</p></section>"
    : seat
      ? [
          `<section id="device-binding">`,
          `<div class="section-head">`,
          `<div><h2>Assignment</h2>`,
          `<p class="dim">Bound to ${esc(seat.name || `Seat ${seat.id}`)} · ID ${seat.id}</p>`,
          `</div>`,
          `<button id="device-open-seat">Open Seat</button>`,
          `</div>`,
          `</section>`,
        ].join("")
      : [
          `<section id="device-binding"><h2>Assignment</h2>`,
          `<p class="dim">Unbound physical device. Assignment uses the same authoritative Seat transaction.</p>`,
          `<div class="assign">`,
          `<label>empty Seat <select id="device-seat" ${assignOptions ? "" : "disabled"}>${assignOptions || "<option>No empty Seats</option>"}</select>`,
          `</label>`,
          `<button id="device-bind" ${assignOptions && d.online ? "" : "disabled"}>Assign</button>`,
          `</div>`,
          `</section>`,
        ].join("");
  const states = deviceFoldStates(d, seat);
  const fold = (key, title, markup) => deviceDetailFold({id: `device.${key}`, title, markup, ...states[key]});
  $("#detail").innerHTML = [
    `<section id="device-summary">${deviceTitleMarkup(displayAlias, d, enabled)}
      <div class="device-summary-facts">
        <span class="device-health ${health === "Healthy" ? "online" : health === "Offline" ? "offline" : ""}">${health === "Healthy" ? "" : "⚠ "}${health}</span>
        <span>Seat: ${seat ? `${esc(seat.name || `Seat ${seat.id}`)} · ID ${seat.id}` : "unbound"}</span>
        ${rssiMarkup}<span class="dim">Last seen: ${d.last_seen ? ago(d.last_seen) : "Not seen this session"}</span>
      </div>${devicePatchSummary(d, states.patch)}
      ${deviceActionsMarkup(d, seat)}</section>`,
    fold("identity", "Identity", `<section>${deviceAliasMarkup({displayAlias, d, hostnamePending, hostnameCurrent, hostnameActionLabel})}${deviceFactsMarkup({d})}</section>`),
    fold("assignment", "Assignment", binding),
    fold("patch", "Patch", patchDiagnostics(d)),
    deviceControlSection(d),
    fold("audio", "Audio", audioSection(d)),
    fold("logging", "Logging", logSection(d)),
    deviceIOFold(d),
    fold("assets", "Assets", deviceAssetsMarkup(d)),
    fold("report", "Report", deviceReportMarkup(d)),
  ].join("");
  updateDeviceFaultRows(d, states);
  bindDeviceDetailControls(d);
  bindPatchDiagnostics(d);
  DeviceIO.bind($("#detail"), d, (kind, data) => ws.send(kind, data));
  if (focusTarget) $("#detail").querySelector(focusTarget)?.focus({preventScroll: true});
}

function devicePatchSummary(d, state) {
  return `<p class="device-patch-sentence${state.problem ? " device-patch-warning" : ""}">${state.problem ? "⚠ " : ""}${esc(devicePatchSentence(d))}</p>`;
}
function updateDevicePatchSummary(d, state) {
  const line = $("#device-summary .device-patch-sentence");
  if (line) line.outerHTML = devicePatchSummary(d, state);
}

function rssiPresentation(raw) {
  if (raw == null || raw === "") {
    return { health: "neutral", text: "wired / unavailable" };
  }
  const value = Number(raw);
  if (!Number.isFinite(value)) {
    return { health: "neutral", text: "wired / unavailable" };
  }
  const health = value >= -60 ? "good" : value >= -75 ? "marginal" : "poor";
  return { health, text: `${raw} dBm · ${health}` };
}

function updateDeviceEnabledControls(d) {
  const enabled = deviceEnabledPresentation(d),
    button = $("#device-enabled-toggle"),
    status = $("#device-enabled-status");
  if (button) button.textContent = d.device_enabled === false ? "Enable" : "Disable";
  if (status) status.value = enabled.terse;
}

function updateDeviceHostnameControls(d) {
  const alias = Identity.primary(d, installation);
  const target = alias.trim().toLowerCase().replace(/\s+/g, "-");
  const pending = d.hostname_status === "pending";
  const current = String(d.hostname || "").toLowerCase() === target;
  const button = $("#device-hostname-set");
  if (button) {
    button.disabled = !d.online || pending || current;
    button.textContent = pending ? "Setting…" : current ? "Hostname set" : d.hostname_status === "err" ? "Retry hostname" : "Set hostname";
  }
  const value = $("#device-hostname-value");
  if (value) value.textContent = d.hostname || "—";
}

function bindDeviceDetailControls(d) {
  const alias = Identity.primary(d, installation),
    registryEntry = installation.device_registry?.[d.uid] || {};
  document.querySelectorAll("#detail [data-action]").forEach(
    (button) =>
      (button.onclick = () => {
        const verb = button.dataset.action;
        if (!confirm(`${actionLabel(verb)} ${alias}?`)) return;
        ws.send("action", { uid: d.uid, verb });
      }),
  );
  document.querySelectorAll("#detail [data-identify]").forEach((button) => (button.onclick = () => ws.send("identify", { uid: d.uid })));
  const openSeat = $("#device-open-seat");
  if (openSeat)
    openSeat.onclick = () => {
      const seat = Object.values(installation.seats || {}).find((item) => item.bound === d.uid);
      if (seat) {
        selectSeat(Number(seat.id));
        activateTab("seats");
      }
    };
  const bind = $("#device-bind");
  if (bind)
    bind.onclick = () => {
      const id = Number($("#device-seat").value);
      if (Number.isInteger(id)) ws.send("bind_seat", { id, uid: d.uid, confirmed: false });
    };
  const aliasSave = $("#device-alias-save");
  if (aliasSave)
    aliasSave.onclick = () => {
      const input = $("#device-alias"),
        value = input.value;
      if (input.reportValidity()) {
        input.blur();
        ws.send("set_device_alias", { uid: d.uid, alias: value });
      }
    };
  const aliasReset = $("#device-alias-reset");
  if (aliasReset)
    aliasReset.onclick = () => {
      if (registryEntry.source !== "custom" || confirm(`Reset custom alias ${alias} to its generated name?`))
        ws.send("reset_device_alias", { uid: d.uid });
    };
  const hostnameSet = $("#device-hostname-set");
  if (hostnameSet) hostnameSet.onclick = () => ws.send("set_device_hostname", { uid: d.uid });
  const enabledToggle = $("#device-enabled-toggle");
  if (enabledToggle)
    enabledToggle.onclick = () => {
      const current = installation.devices?.[d.uid] || d;
      ws.send("set_device_enabled", { uid: d.uid, value: current.device_enabled === false ? 1 : 0 });
    };
  bindAudioControls(d);
  bindLogControls(d);
  bindDeviceControl(d);
  const forget = $("#device-forget");
  if (forget)
    forget.onclick = () => forgetDevice(d);
  $("#refresh-report").onclick = () => ws.send("request_report", { uid: d.uid });
  const openAssets = $("#device-open-assets");
  if (openAssets)
    openAssets.onclick = () => {
      assetPicker.set([d.uid]);
      activateTab("assets");
    };
}

function bindDeviceControl(d) {
  const fold = $("#device-control"), body = $("#device-control-body");
  if (!fold || !body) return;
  const sync = () => {
    body.hidden = !fold.open;
    $("#device-control-toggle").setAttribute("aria-expanded", String(fold.open));
    if (fold.open) deviceSurface.bind(body);
  };
  fold.addEventListener("toggle", sync);
  sync();
}

function bindAudioControls(d) {
  const audio = d.report?.audio,
    card = $("#audio-card"),
    rate = $("#audio-rate"),
    period = $("#audio-period"),
    nperiods = $("#audio-nperiods"),
    apply = $("#audio-apply");
  if (!audio?.configured || !card || !rate || !period || !nperiods || !apply) return;
  const cards = Array.isArray(audio.cards) ? audio.cards : [];
  const config = () => {
    const selected = cards.find((item) => item.id === card.value);
    const retainMixer =
      card.value === audio.configured.card &&
      (audio.configured.mixer_control == null || selected?.mixer_controls?.includes(audio.configured.mixer_control));
    return {
      card: card.value,
      mixer_control: retainMixer ? audio.configured.mixer_control : null,
      sample_rate: Number(rate.value),
      period_size: Number(period.value),
      nperiods: Number(nperiods.value),
    };
  };
  const refresh = () => {
    const value = config(),
      selected = cards.find((item) => item.id === value.card);
    apply.disabled = !d.online || audio.status === "applying" || !selected || audioConfigEqual(value, audio.configured);
    const latency = Math.round(((value.period_size * value.nperiods) / value.sample_rate) * 10000) / 10;
    const output = $("#audio-latency");
    if (output) output.textContent = `${latency} ms`;
  };
  card.onchange = refresh;
  [rate, period, nperiods].forEach((control) => (control.onchange = refresh));
  refresh();
  apply.onclick = () => {
    const desired = config();
    if (
      !confirm(`Restart the audio engine on ${Identity.primary(d, installation)}? Audio will stop briefly while these settings are tested.`)
    )
      return;
    apply.disabled = true;
    const feedback = $("#audio-feedback");
    if (feedback) {
      feedback.className = "";
      feedback.value = "Applying settings and restarting audio…";
    }
    ws.send("set_audio_config", { uid: d.uid, config: desired });
  };
}

function bindLogControls(d) {
  const log = d.report?.log,
    select = $("#log-destination"),
    apply = $("#log-apply");
  if (!log?.destination || !select || !apply) return;
  const refresh = () => {
    apply.disabled = !d.online || select.value === log.destination;
  };
  select.onchange = () => {
    logDestinationDrafts.set(d.uid, select.value);
    refresh();
  };
  refresh();
  apply.onclick = () => {
    const destination = select.value;
    logDestinationDrafts.delete(d.uid);
    const feedback = $("#log-feedback");
    if (feedback) {
      feedback.className = "";
      feedback.value = "Saving log destination…";
    }
    apply.disabled = true;
    ws.send("set_log_config", { uid: d.uid, destination });
  };
}

function deviceRosterButton({ classes, d, seat, status, assignment, problems }) {
  const tip = deviceRosterTip(d, seat, problems);
  const signal = rssiPresentation(d.rssi);
  const bars = signal.health === "good" ? 4 : signal.health === "marginal" ? 2 : signal.health === "poor" ? 1 : 0;
  const dot = identifyDot(d, status, Tip.attrs(`${status === "online" ? "Online: receiving heartbeats." : status === "crashed" ? "Online; audio engine stopped." : "Offline: no recent heartbeat."}${d.online ? " Click to Identify this device." : " Identify is unavailable."}\n${tip}`, { label: status }));
  return [
    `<button class="device-row ${classes}" data-uid="${esc(d.uid)}" ${Tip.attrs(tip, { control: true })}>${dot}`,
    `<strong class="device-roster-name">${esc(Identity.primary(d, installation))}</strong>`,
    // A wired or unreported node has no reading, so it draws no bars: four grey ghosts read as lost signal.
    bars ? `<span class="device-signal" ${Tip.attrs(`Wi-Fi signal: ${signal.text}. Good: −60 dBm or better; marginal: −61 to −75; poor: below −75.`, { label: `Signal: ${signal.health}` })}>${
      [1, 2, 3, 4].map(n => `<i class="${n <= bars ? "filled" : ""}"></i>`).join("")}</span>` : "",
    `<small class="device-binding-badge" ${Tip.attrs(`Seat assignment: ${seat ? `${seat.name || `Seat ${seat.id}`} · ID ${seat.id}.` : "unbound. Bind this device to a Seat in its detail pane."}${d.revoking_assignment ? " Clearing a stale assignment before it can be rebound." : ""}`)}>${esc(assignment)}</small>`,
    problems.length ? `<span class="device-exception" data-problem="${problems[0].key}" ${Tip.attrs(tip)}><span aria-hidden="true">⚠</span> ${esc(problems[0].label)}</span>` : "",
    `</button>`,
  ].join("");
}

function deviceEnabledMarkup(enabled, slash) {
  const unsettled = enabled.status && !["current", "confirmed"].includes(enabled.status);
  return [
    `<span class="device-enabled-indicator ${enabled.desired ? "enabled" : "disabled"} ${unsettled ? "unsettled" : ""}"`,
    ` data-device-enabled-indicator data-enabled-status="${esc(enabled.status || "current")}"`,
    ` role="img" aria-label="${esc(enabled.label)}" title="${esc(enabled.label)}">`,
    `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5L6 9H3v6h3l5 4V5z"></path>`,
    `<path d="M15.5 9.5a4 4 0 010 5"></path>${slash}</svg>`,
    `</span>`,
  ].join("");
}

function installedPatchRow(patch) {
  return [
    `<tr><td>${esc(patch.name)}</td>`,
    `<td>${patch.active ? "active" : "inactive"}</td>`,
    `<td>${patch.manifest ? "valid" : "invalid"}</td>`,
    `<td>${copyIdentity(patch.fingerprint, "unreported")}</td></tr>`,
  ].join("");
}

function deviceTitleMarkup(displayAlias, d, enabled) {
  return [
    `<div class="section-head device-title"><h2 class="title-tab">${esc(displayAlias)} ${d.undeclared ? '<b class="badge">UNDECLARED</b>' : ""}</h2>`,
    `<div class="device-enabled-control"><output id="device-enabled-status" aria-live="polite">${esc(enabled.terse)}</output>`,
    `<button id="device-enabled-toggle">${d.device_enabled === false ? "Enable" : "Disable"}</button>`,
    `</div>`,
    `</div>`,
  ].join("");
}

function deviceAliasMarkup({ displayAlias, d, hostnamePending, hostnameCurrent, hostnameActionLabel }) {
  return [
    `<div class="assign device-alias-editor">`,
    `<label>device alias <input id="device-alias" type="text" maxlength="25" ` +
      `pattern="[A-Za-z]{2,12} [A-Za-z]{2,12}" value="${esc(displayAlias)}"></label>`,
    `<button id="device-alias-save">Rename</button>`,
    `<button id="device-alias-reset">Reset</button>`,
    `<button id="device-hostname-set" ${!d.online || hostnamePending || hostnameCurrent ? "disabled" : ""}>${hostnameActionLabel}</button>`,
    `</div>`,
  ].join("");
}

function frameworkReceiptText(receipt) {
  if (receipt.status === "err" && receipt.phase === "provision") {
    return "Update bopOS needs device setup. Run bopos update on this device, then try again.";
  }
  return `${receipt.status} ${receipt.phase || "unknown"}`;
}

function deviceFactsMarkup({ d }) {
  return [
    `<dl>`,
    `<dt>Hostname</dt>`,
    `<dd id="device-hostname-value">${esc(d.hostname || "—")}</dd>`,
    `<dt>UID</dt>`,
    `<dd><code>${esc(d.uid)}</code>`,
    `</dd>`,
    `<dt>Version</dt>`,
    `<dd data-device-fact="version">${nodeVersionMarkup(d.report, d.version)}</dd>`,
    `<dt>Engine</dt>`,
    `<dd>${d.engine_alive == null ? "unreported" : d.engine_alive ? "alive" : "stopped"}</dd>`,
    `<dt>Wi-Fi network</dt>`,
    `<dd data-device-fact="wifi-network">${esc(d.report?.wifi?.active || "—")}</dd>`,
    `<dt>Wi-Fi list</dt>`,
    `<dd><span data-wifi-sync>${esc(d.report?.wifi ? d.wifi_sync || "unreported" : "unreported")}</span></dd>`,
    (d.report?.wifi?.unmanaged || []).length ? `<dt>Unlisted network</dt><dd>${window.WifiNetworks?.unmanaged(d) || ""}</dd>` : "",
    `<dt>IP</dt>`,
    `<dd>${esc(d.ip)}</dd>`,
    `<dt>Converged</dt>`,
    `<dd data-device-fact="converged">${
      d.rev ? `${
      esc(d.rev.sha)
      } (${
      esc(d.rev.model)
      }, ${
      ago(d.rev.at)
      })${
      d.rev.status ? ` · ${esc(frameworkReceiptText(d.rev))}` : ""
      }` : "—"
      }</dd>`,
    `</dl>`,
  ].join("");
}

function deviceActionsMarkup(d, seat) {
  return `<div class="device-summary-actions"><div class="btn-row">
    <button class="btn-primary" data-identify ${Tip.attrs("Flash this device's light.", {control: true})} ${d.online ? "" : "disabled"}>Identify</button>
    ${["reboot", "restart-engine", "updatebopos"].map(v => `<button data-action="${v}" ${d.online ? "" : "disabled"}>${actionLabel(v)}</button>`).join("")}
    </div><div class="btn-row device-danger-actions">
      <button class="btn-danger" id="device-forget">Forget</button>
      <button class="btn-danger" data-action="shutdown" ${d.online ? "" : "disabled"}>${actionLabel("shutdown")}</button>
    </div></div>`;
}

function deviceAssetsMarkup(d) {
  return [
    `<section class="device-assets-summary">`,
    `<div class="section-head">`,
    `<div><h2>Assets</h2>`,
    `<p class="dim">${!Array.isArray(d.assets) ? "Inventory not yet reported" : `${d.assets.length} installed slot${d.assets.length === 1 ? "" : "s"}`}</p>`,
    `</div>`,
    `<button id="device-open-assets">Open Assets</button>`,
    `</div>`,
    `</section>`,
  ].join("");
}

// The patch-diagnostics line: the node's version as nodeVersionMarkup shows it.
function boposVersion(report, heartbeatHash) {
  return `bopOS ${nodeVersionMarkup(report, heartbeatHash)}`;
}

function deviceReportMarkup(d) {
  return `<section><div class="section-head"><h2>Report</h2><button id="refresh-report" ${
    d.online ? "" : "disabled"
    }>Refresh report</button></div>${
    report(d.report)
    }</section>`;
}

// Static controls use the same accessible tooltip helper as dynamic rows.
[
  ["#forget-offline", "Forget offline unbound devices. Bound devices are kept. Asks for confirmation."],
  ['[data-all="reboot"]', "Reboot all devices. Audio stops while they restart. Asks for confirmation."],
  ['[data-all="updatebopos"]', "Update bopOS on all devices. Asks for confirmation."],
  ['[data-all="shutdown"]', "Shutdown All: power down all physical devices. Asks for confirmation."],
].forEach(([selector, text]) => Tip.attach(document.querySelector(selector), text, { control: true }));
