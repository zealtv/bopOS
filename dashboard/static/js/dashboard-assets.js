// Asset catalog and observed inventory for one eligible physical device, or the fleet.
let assetQueue = { jobs: [], running: false, finished: false, concurrency: 1 };
const assetJobRows = new Map(); // job id -> { el, html }; only a changed row is touched
let assetSendActions = "";
let assetSendingKey = "";
const ASSET_JOB_STATE = { waiting: "waiting", running: "fetching", done: "done", failed: "failed", skipped: "skipped" };
const ASSET_JOB_END = ["done", "failed", "skipped"];
function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function assetTargets() {
  const seats = Object.values(installation.seats || {}),
    devices = Object.values(installation.devices || {});
  const assigned = new Set(seats.map((seat) => seat.bound).filter(Boolean));
  return devices
    .map((device) => {
      const reasons = [];
      if (device.virtual) reasons.push("simulation");
      if (!device.online) reasons.push("offline");
      if (!device.virtual && !assigned.has(device.uid)) reasons.push("unassigned");
      return { device, reasons, eligible: reasons.length === 0 };
    })
    .sort(
      (a, b) =>
        Number(b.eligible) - Number(a.eligible) ||
        Identity.primary(a.device, installation).localeCompare(Identity.primary(b.device, installation)),
    );
}
// The picker prunes a stale or ineligible choice to the first eligible chip, so
// the "did the chosen device go away" fallback that used to live here is the
// component's (02-component-unification/07).
function selectedAssetDevice(targets = assetTargets()) {
  const chosen = assetPicker.selection()[0];
  return targets.find((target) => target.eligible && target.device.uid === chosen)?.device || null;
}
function assetAllSelected() {
  return assetPicker.selection()[0] === "all";
}
function eligibleAssetDevices(targets = assetTargets()) {
  return targets.filter((target) => target.eligible).map((target) => target.device);
}
// What a slot looks like across the fleet: how many eligible devices are current,
// stale, absent or unknown, and how many a send would actually write to.
function assetFleetSummary(devices, item) {
  const counts = { current: 0, stale: 0, absent: 0, unknown: 0 };
  for (const device of devices) counts[assetInventoryState(device, item).label] += 1;
  const parts = ["current", "stale", "absent", "unknown"].filter((label) => counts[label]).map((label) => `${counts[label]} ${label}`);
  return { counts, text: parts.join(" · ") || "no devices", pending: devices.length - counts.current };
}
function assetSlotSending(slot) {
  return (assetQueue.jobs || []).some((job) => job.slot === slot && (job.state === "waiting" || job.state === "running"));
}
function assetInventoryState(device, item) {
  if (!device || device.assets === null || !Array.isArray(device.assets)) return { label: "unknown", installed: null };
  const installed = device.assets.find((asset) => asset.name === item.name);
  if (!installed) return { label: "absent", installed: null };
  if (installed.fingerprint === null || typeof installed.fingerprint !== "string") return { label: "unknown", installed };
  return { label: installed.fingerprint === item.fingerprint ? "current" : "stale", installed };
}
function assetFacts(item) {
  const modified = Number(item.modified);
  const timestamp = Number.isFinite(modified) && modified > 0 ? new Date(modified * 1000) : null;
  return [
    `<dl class="asset-facts">`,
    `<dt>Files</dt>`,
    `<dd>${item.files == null ? "unknown" : esc(item.files)}</dd>`,
    `<dt>Size</dt>`,
    `<dd>${item.bytes == null ? "unknown" : formatBytes(item.bytes)}</dd>`,
    `<dt>Modified</dt>`,
    `<dd>${timestamp ? `<time datetime="${timestamp.toISOString()}">${timestamp.toLocaleString()}</time>` : "unknown"}</dd>`,
    `<dt>Fingerprint</dt>`,
    `<dd>${copyIdentity(item.fingerprint)}</dd>`,
    `</dl>`,
  ].join("");
}
function assetLiveState(device, slot, observed) {
  const phase = device?.fetch?.[slot];
  if (phase === "sent" || phase === "queued") return "queued";
  if (phase === "fetching") return "fetching";
  if (phase === "err") return "failed";
  if (phase === "timeout") return "timed out";
  return observed;
}
function assetCatalogRow(device, item) {
  const observed = assetInventoryState(device, item),
    state = assetLiveState(device, item.name, observed.label);
  const pending =
    state === "queued" ||
    state === "fetching" ||
    (assetQueue.jobs || []).some(
      (job) => job.uid === device?.uid && job.slot === item.name && (job.state === "waiting" || job.state === "running"),
    );
  let action = "",
    actionLabel = "";
  if (observed.label === "absent") {
    action = "send";
    actionLabel = "Send";
  } else if (observed.label === "stale") {
    action = "update";
    actionLabel = "Update";
  } else if (observed.label === "unknown") {
    action = "send-update";
    actionLabel = "Send / update";
  }
  const unavailable = !device || pending;
  const reason = !device ? "Choose an online, assigned physical device" : pending ? "Transfer already in progress" : "";
  const target = device ? Identity.primary(device, installation) : "selected device";
  const primaryLabel = esc(`${actionLabel} ${item.name} to ${target}`);
  const primary = action
    ? `<button data-asset-action="${action}" aria-label="${primaryLabel}" ` +
      `${unavailable ? `disabled title="${esc(reason)}"` : ""}>${actionLabel}</button>`
    : "";
  // Remove is offered on any installed catalog pack (current/stale/unknown),
  // not just device-only extras. The active-slot warning lives in
  // confirmAssetAction; server + node treat the drop by name (39-remove-installed-pack-from-device).
  const removable = device && observed.installed;
  const remove = removable ? assetRemoveButton(device, item, pending) : "";
  const controls = `${primary}${remove}` || '<span class="asset-no-action">No action needed</span>';
  return [
    `<article class="asset-row" data-slot="${esc(item.name)}" data-state="${esc(state)}">`,
    `<div class="asset-row-main"><strong>${esc(item.name)}</strong>${assetFacts(item)}</div>`,
    `<span class="asset-state asset-state-${state.replace(/[^a-z0-9]+/gi, "-")}" role="status" aria-live="polite">${esc(state)}</span>`,
    `<div class="asset-row-action">${controls}</div>`,
    `</article>`,
  ].join("");
}
function assetFleetRow(devices, item) {
  const summary = assetFleetSummary(devices, item),
    sending = assetSlotSending(item.name),
    action = summary.pending
      ? `<button data-asset-action="send-all" aria-label="${esc(`Send ${item.name} to ${summary.pending} devices`)}" ` +
        `${sending ? 'disabled title="Already being sent"' : ""}>Send to ${summary.pending}</button>`
      : '<span class="asset-no-action">No action needed</span>';
  return [
    `<article class="asset-row asset-row-fleet" data-slot="${esc(item.name)}" data-state="${sending ? "fetching" : "fleet"}">`,
    `<div class="asset-row-main"><strong>${esc(item.name)}</strong>${assetFacts(item)}</div>`,
    `<span class="asset-fleet-state">${
      sending ? '<span class="asset-state asset-state-fetching" role="status">sending</span>' : ""
    }<span class="asset-fleet-summary">${esc(summary.text)}</span></span>`,
    `<div class="asset-row-action">${action}</div>`,
    `</article>`,
  ].join("");
}
function assetExtraRow(device, item) {
  const state = assetLiveState(device, item.name, "extra"),
    pending = state === "queued" || state === "fetching";
  return [
    `<article class="asset-row asset-extra" data-slot="${esc(item.name)}" data-state="${esc(state)}">`,
    `<div class="asset-row-main"><strong>${esc(item.name)}</strong>${assetFacts(item)}</div>`,
    `<span class="asset-state asset-state-${state.replace(/[^a-z0-9]+/gi, "-")}" role="status" aria-live="polite">${esc(state)}</span>`,
    `<div class="asset-row-action">`,
    assetRemoveButton(device, item, pending),
    `</div>`,
    `</article>`,
  ].join("");
}
function assetIsActive(device, slot) {
  return Array.isArray(device?.active_asset_slots) && device.active_asset_slots.includes(slot);
}

function assetRemoveButton(device, item, pending) {
  const label = esc(`Remove ${item.name} from ${Identity.primary(device, installation)}`);
  return `<button class="btn-danger" data-asset-action="remove" aria-label="${label}" ` +
    `${pending ? 'disabled title="Transfer already in progress"' : ""}>Remove</button>`;
}
function confirmAssetAction(device, slot, action) {
  const active = assetIsActive(device, slot);
  if (action === "remove") {
    if (active)
      return confirm(
        `Asset slot "${slot}" is declared by the active patch. Removing it can immediately break the running ` +
          `patch. Safer sequence: send a new side-by-side generation, switch the patch, ` +
          `then remove the old slot. Remove anyway?`,
      );
    return confirm(`Remove asset slot "${slot}" from ${Identity.primary(device, installation)}?`);
  }
  if (active)
    return confirm(
      `Asset slot "${slot}" is declared by the active patch. Updating it in place can expose the running ` +
        `engine to a partial update or broken files. Safer sequence: send a new ` +
        `side-by-side generation, switch the patch, then remove the old slot. ${action === "update" ? "Update" : action === "send" ? "Send" : "Send / update"} anyway?`,
    );
  return true;
}
// One confirmation for a whole send, naming the devices whose running patch
// declares the slot. The host refuses the send without it.
function confirmFleetAssetSend(devices, item) {
  const affected = devices.filter(
    (device) => assetIsActive(device, item.name) && assetInventoryState(device, item).label !== "current",
  );
  if (!affected.length) return { ok: true, affected: false };
  const names = affected.map((device) => Identity.primary(device, installation)).join(", ");
  const ok = confirm(
    `Asset slot "${item.name}" is declared by the active patch on ${names}. Updating it in place can expose the ` +
      `running engine to a partial update or broken files. Safer sequence: send a new side-by-side ` +
      `generation, switch the patch, then remove the old slot. Send anyway?`,
  );
  return { ok, affected: true };
}
function resolveAssetFeedback(device) {
  const pending = assetFeedbackPending;
  if (!pending || !device || device.uid !== pending.uid || !Array.isArray(device.assets)) return;
  const observedAt = Number(device.assets_observed_at) || 0;
  if (observedAt <= pending.observedAt) return;
  const installed = device.assets.find((item) => item.name === pending.slot);
  const resolved = pending.action === "remove" ? !installed : installed?.fingerprint === pending.fingerprint;
  if (!resolved) return;
  assetFeedback =
    pending.action === "remove"
      ? `Removed ${pending.slot} from ${Identity.primary(device, installation)}; confirmed by observed inventory.`
      : `${pending.slot} is current on ${Identity.primary(device, installation)}; confirmed by observed inventory.`;
  assetFeedbackPending = null;
}
// The device domain of the shared target picker: All eligible devices or one,
// and every discovered device present — an ineligible one is visible but
// disabled, wearing the reason it cannot be chosen. Remove stays single-device.
const assetPicker = window.TargetPicker.create({
  host: $("#asset-target-host"),
  id: "assets",
  storageKey: "bopos.target.assets",
  spec: () => ({
    label: "device",
    allowAll: true,
    allLabel: `All · ${eligibleAssetDevices().length} device${eligibleAssetDevices().length === 1 ? "" : "s"}`,
    allDisabled: eligibleAssetDevices().length === 0,
    multiple: false,
    emptySummary: "No devices discovered",
    emptyTerse: "none",
    sections: window.TargetPicker.deviceSections(
      assetTargets().map((target) => ({
        uid: target.device.uid,
        label: Identity.primary(target.device, installation),
        sub: target.reasons.join(", ") || null,
        title: target.reasons.length ? target.reasons.join(" · ") : null,
        disabled: !target.eligible,
      })),
    ),
  }),
  onChange: () => {
    assetFeedback = "";
    renderAssets();
  },
});
function renderAssets() {
  const catalog = $("#asset-catalog"),
    extras = $("#asset-extras");
  if (!catalog || !extras) return;
  const active = document.activeElement,
    focusRow = active?.closest?.("[data-slot]"),
    focusSlot = focusRow?.dataset.slot,
    focusAction = active?.dataset?.assetAction,
    focusRefresh = active?.id === "asset-refresh";
  // Render the picker first: pruning a departed or now-ineligible device is
  // part of rendering it, and everything below reads the resolved choice.
  assetPicker.render();
  const targets = assetTargets(),
    device = selectedAssetDevice(targets),
    all = assetAllSelected(),
    fleet = all ? eligibleAssetDevices(targets) : [];
  resolveAssetFeedback(device);
  $("#asset-catalog-summary").textContent =
    `${
      distribution.assets.length
      } host slot${
      distribution.assets.length === 1 ? "" : "s"
      }${
      all ? ` · ${fleet.length} target device${fleet.length === 1 ? "" : "s"}` : device ? ` · compared with ${
      Identity.primary(device, installation)
      }` : ""
      }`;
  $("#asset-feedback").textContent = assetFeedback;
  // Every device message runs this, many times a second with a fleet online
  // and more while a transfer runs. Rebuilding rows that would come out the
  // same drops hover and a half-made click, so draw only what changed.
  drawAssetHtml(
    catalog,
    distribution.assets.length
      ? distribution.assets.map((item) => (all ? assetFleetRow(fleet, item) : assetCatalogRow(device, item))).join("")
      : '<p class="empty">No asset slots in the host catalog.</p>',
  );
  const hostNames = new Set(distribution.assets.map((item) => item.name));
  const extraItems = device && Array.isArray(device.assets) ? device.assets.filter((item) => !hostNames.has(item.name)) : [];
  const inventoryBanner = all
    ? `<p class="asset-inventory-note current">Sending to every online, assigned device. A device that already holds the current slot is skipped when its turn comes.</p>`
    : !device
    ? '<p class="asset-inventory-note">Choose an eligible target to compare its observed inventory.</p>'
    : !Array.isArray(device.assets)
      ? '<p class="asset-inventory-note unknown">Inventory unknown — this node has not ' +
        "replied yet, or does not support asset inventory.</p>"
      : `<p class="asset-inventory-note current">Observed ${
        device.assets.length
        } installed slot${
        device.assets.length === 1 ? "" : "s"
        }${
        device.assets_observed_at ? ` · ${
        ago(device.assets_observed_at)
        }` : ""
        }.</p>`;
  const quarantine = device?.assets_quarantine?.length
    ? `<p class="asset-inventory-note unknown">Inventory incomplete: ${
      device.assets_quarantine.length
      } malformed entr${
      device.assets_quarantine.length === 1 ? "y was" : "ies were"
      } excluded.</p>`
    : "";
  drawAssetHtml(extras, `${inventoryBanner}${quarantine}${
    extraItems.length
      ? [
          `<div class="asset-extras-heading"><h3>Device-only slots</h3>`,
          `<p class="dim">Installed on this device but absent from the host catalog.</p>`,
          `</div>${extraItems.map((item) => assetExtraRow(device, item)).join("")}`,
        ].join("")
      : ""
  }`);
  document.querySelectorAll("#tab-assets [data-asset-action]").forEach(
    (button) =>
      (button.onclick = () => {
        const row = button.closest("[data-slot]"),
          slot = row.dataset.slot,
          action = button.dataset.assetAction;
        if (action === "send-all") {
          const hostItem = distribution.assets.find((item) => item.name === slot);
          if (!hostItem) return;
          const confirmed = confirmFleetAssetSend(fleet, hostItem);
          if (!confirmed.ok) return;
          assetFeedbackPending = null;
          assetFeedback = `Queued ${slot} for ${assetFleetSummary(fleet, hostItem).pending} devices.`;
          $("#asset-feedback").textContent = assetFeedback;
          ws.send("send_distribution", { uid: "all", kind: "asset", name: slot, confirmed_active: confirmed.affected });
          return;
        }
        if (!device || !confirmAssetAction(device, slot, action)) return;
        assetFeedback =
          action === "remove"
            ? `Removing ${slot} from ${Identity.primary(device, installation)}…`
            : `${action === "update" ? "Updating" : "Sending"} ${slot} to ${Identity.primary(device, installation)}…`;
        const hostItem = distribution.assets.find((item) => item.name === slot);
        assetFeedbackPending = {
          uid: device.uid,
          slot,
          action,
          observedAt: Number(device.assets_observed_at) || 0,
          fingerprint: hostItem?.fingerprint || null,
        };
        $("#asset-feedback").textContent = assetFeedback;
        if (action === "remove") ws.send("drop_distribution", { uid: device.uid, kind: "asset", name: slot });
        else ws.send("send_distribution", { uid: device.uid, kind: "asset", name: slot, confirmed_active: assetIsActive(device, slot) });
      }),
  );
  $("#asset-refresh").onclick = () => {
    assetFeedback = "Refreshing host catalog…";
    $("#asset-feedback").textContent = assetFeedback;
    ws.send("refresh_distribution", {});
  };
  // Carry focus across a rebuild without scrolling to it: the operator may
  // have scrolled away from the button they last pressed, and a scrolling
  // focus() pulled the page back to that row on every heartbeat (2026-12-19).
  if (active?.isConnected) return;
  if (focusSlot && focusAction)
    document
      .querySelector(`#tab-assets [data-slot="${CSS.escape(focusSlot)}"] [data-asset-action="${CSS.escape(focusAction)}"]`)
      ?.focus({ preventScroll: true });
  else if (focusRefresh) $("#asset-refresh").focus({ preventScroll: true });
}
function drawAssetHtml(element, html) {
  if (element._assetHtml === html) return;
  element.innerHTML = html;
  element._assetHtml = html;
}

// The send queue: devices an asset slot is going to, a few at a time. The host
// owns it (`asset_queue`); a dashboard restart empties it, and the rows then
// fall back to each device's own observed inventory.
function assetJobName(job) {
  const device = installation.devices?.[job.uid];
  return device ? Identity.primary(device, installation) : job.uid;
}
function assetJobBar(job) {
  const total = job.bytes_total;
  if (job.state === "running" && !total)
    return `<div class="asset-bar asset-bar-indeterminate" role="progressbar" aria-label="Transfer progress unknown"><span></span></div>`;
  const percent =
    job.state === "done" ? 100 : total ? Math.min(100, Math.floor((100 * job.bytes_sent) / total)) : 0;
  const value = job.state === "running" || total ? ` aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"` : "";
  return `<div class="asset-bar${job.state === "failed" ? " asset-bar-failed" : ""}" role="progressbar"${value} aria-label="Transfer progress"><span style="width:${percent}%"></span></div>`;
}
// How a finished job's time split: bytes flowing against the device checking files.
function assetSeconds(s) {
  return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
}
function assetJobTiming(job) {
  return `${assetSeconds(job.flowing_s)} sending, ${assetSeconds(job.quiet_s)} checking`;
}
function assetJobDetail(job) {
  if (job.state === "waiting") return job.slot;
  if (job.state === "skipped") return job.reason || "skipped";
  if (job.state === "failed") return job.error || "failed";
  if (job.state === "done") return job.flowing_s == null ? job.slot : `${job.slot} · ${assetJobTiming(job)}`;
  // no bytes served yet: the device is still comparing the files it holds
  if (!job.bytes_sent) return "checking files…";
  if (job.bytes_total)
    return `${Math.min(100, Math.floor((100 * job.bytes_sent) / job.bytes_total))}% · ${formatBytes(job.bytes_sent)} of ${formatBytes(job.bytes_total)}`;
  return `${formatBytes(job.bytes_sent)} sent`;
}
function assetJobMarkup(job) {
  const name = assetJobName(job),
    state = ASSET_JOB_STATE[job.state] || job.state;
  return [
    `<article class="asset-job" data-job="${job.id}" data-uid="${esc(job.uid)}" data-state="${esc(state)}">`,
    `<strong class="asset-job-name">${esc(name)}</strong>`,
    `<span class="asset-state asset-state-${esc(state)}" role="status">${esc(state)}</span>`,
    assetJobBar(job),
    `<div class="asset-job-detail">${esc(assetJobDetail(job))}${
      job.state === "failed"
        ? ` <button data-asset-job-retry="${job.id}" aria-label="${esc(`Retry ${job.slot} to ${name}`)}">Retry</button>`
        : ""
    }</div>`,
    `</article>`,
  ].join("");
}
function renderAssetSend() {
  const list = $("#asset-send-jobs");
  if (!list) return;
  const jobs = assetQueue.jobs || [],
    panel = $("#asset-send-panel"),
    select = $("#asset-send-concurrency");
  if (select && document.activeElement !== select) select.value = String(assetQueue.concurrency || 1);
  const finished = jobs.filter((job) => ASSET_JOB_END.includes(job.state)).length,
    sent = jobs.reduce((sum, job) => sum + (Number(job.bytes_sent) || 0), 0);
  panel.dataset.active = jobs.length ? "true" : "false";
  $("#asset-send-note").textContent = jobs.length
    ? `${finished} of ${jobs.length} device${jobs.length === 1 ? "" : "s"} finished${sent ? ` · ${formatBytes(sent)} sent` : ""}.`
    : "Nothing is being sent.";
  const overall = $("#asset-send-overall");
  overall.hidden = !jobs.length;
  const share = jobs.length ? Math.round((100 * finished) / jobs.length) : 0;
  overall.setAttribute("aria-valuenow", String(share));
  overall.firstElementChild.style.width = `${share}%`;
  // Touch only the rows whose markup changed: a bytes tick moves the few
  // running rows, not every one of 49.
  const wanted = new Set(jobs.map((job) => job.id));
  for (const [id, row] of assetJobRows)
    if (!wanted.has(id)) {
      row.el.remove();
      assetJobRows.delete(id);
    }
  let previous = null;
  for (const job of jobs) {
    const html = assetJobMarkup(job);
    let row = assetJobRows.get(job.id);
    if (!row || row.html !== html) {
      const holder = document.createElement("div");
      holder.innerHTML = html;
      const el = holder.firstElementChild,
        retry = el.querySelector("[data-asset-job-retry]"),
        refocus = row?.el.contains(document.activeElement) && document.activeElement.dataset.assetJobRetry;
      if (retry) retry.onclick = () => ws.send("retry_asset_job", { id: job.id });
      if (row) row.el.replaceWith(el);
      row = { el, html };
      assetJobRows.set(job.id, row);
      if (refocus && retry) retry.focus({ preventScroll: true });
    }
    const expected = previous ? previous.nextElementSibling : list.firstElementChild;
    if (row.el !== expected) list.insertBefore(row.el, expected);
    previous = row.el;
  }
  followRunningAssetJob(list);
  const actions = [
    jobs.some((job) => job.state === "waiting")
      ? `<button id="asset-cancel-remaining" data-tip="Waiting devices are dropped. A device already fetching finishes: a transfer can't be cancelled on the device.">Cancel remaining</button>`
      : "",
    assetQueue.finished ? `<button id="asset-dismiss-queue">Dismiss</button>` : "",
  ].join("");
  if (actions !== assetSendActions) {
    assetSendActions = actions;
    $("#asset-send-actions").innerHTML = actions;
    const cancel = $("#asset-cancel-remaining"),
      dismiss = $("#asset-dismiss-queue");
    if (cancel) cancel.onclick = () => ws.send("cancel_asset_queue", {});
    if (dismiss) dismiss.onclick = () => ws.send("dismiss_asset_queue", {});
  }
  renderAssetCatalogSending();
}
// With 49 rows the list scrolls inside its card. Keep the running device in view
// unless the operator has just scrolled the list themselves.
let assetListTouched = 0;
function followRunningAssetJob(list) {
  if (!list.dataset.bound) {
    list.dataset.bound = "1";
    for (const type of ["wheel", "touchmove", "pointerdown", "keydown"])
      list.addEventListener(type, () => (assetListTouched = Date.now()), { passive: true });
  }
  if (Date.now() - assetListTouched < 10000) return;
  const running = list.querySelector('.asset-job[data-state="fetching"]');
  if (!running) return;
  const top = running.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
  if (top < list.scrollTop || top + running.offsetHeight > list.scrollTop + list.clientHeight)
    list.scrollTop = Math.max(0, top - running.offsetHeight);
}
// The catalog's "sending" mark follows the queue without redrawing every row.
function renderAssetCatalogSending() {
  const key = (assetQueue.jobs || [])
    .filter((job) => job.state === "waiting" || job.state === "running")
    .map((job) => job.slot)
    .sort()
    .join("|");
  if (key === assetSendingKey) return;
  assetSendingKey = key;
  renderAssets();
}
$("#asset-send-concurrency").onchange = (event) =>
  ws.send("set_asset_send_concurrency", { value: Number(event.target.value) });
