/* The Settings tab: read-only facts about the dashboard host, from `state`
   (`host_*`, `osc_contract_version`, `storage_schema`), the theme picker (theme.js),
   the workspace (`state.workspace`; counts and sizes from ws `workspace_summary`,
   asked for when the location changes and when the tab opens) and the
   installation's event lead time (`event_lead_ms`, ws `set_event_lead`) and the
   time server (`state.time_server`, ws `set_time_server`). */
(function () {
  const $id = (id) => document.getElementById(id);
  const set = (id, value, fallback = "—") => {
    const target = $id(id);
    if (target) target.textContent = value === null || value === undefined || value === "" ? fallback : String(value);
  };
  const BUILD_NOTES = {
    release: "this checkout is the tagged release",
    dev: "a development checkout, past the release tag",
    export: "a copy of the files without a git checkout",
    unknown: "no valid VERSION file",
  };

  const FOLDER_NOUNS = {projects: ["project", "projects"], patches: ["patch", "patches"],
                        assets: ["slot", "slots"]};
  const HOST_FILES = "device names, performance mode, saved Wi-Fi passphrases";
  // Open in Finder opens a window on the host's screen, so only a page on the
  // host itself offers it (the server checks too).
  const ON_HOST = ["localhost", "127.0.0.1", "[::1]", "::1"].includes(location.hostname);
  let workspace = null;
  let workspaceKey = "";
  let workspaceSummary = null;

  function sizeText(bytes) {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let value = Number(bytes) || 0, unit = 0;
    while (value >= 1000 && unit < units.length - 1) { value /= 1000; unit += 1; }
    const shown = unit === 0 || value >= 100 ? String(Math.round(value)) : value.toFixed(1).replace(/\.0$/, "");
    return `${shown} ${units[unit]}`;
  }

  function sourceText(info) {
    if (info.source === "flag") return "from --workspace on the command line";
    if (info.source === "settings") return info.chosen ? `chosen here on ${info.chosen}` : "chosen here";
    if (info.source === "old-layout") return "the bopOS folder, laid out as before the workspace; the dashboard's start-up lines say how to move in";
    return "workspace/ in the bopOS folder (default)";
  }

  // The workspace's pd link, which lets patches' ../../pd declares find bopOS.
  const LINK_NOTES = {
    linked: "linked to this bopOS folder",
    missing: "missing; the dashboard makes it when it starts",
    elsewhere: "points at another bopOS folder; the dashboard repairs it when it starts",
    blocked: "a real pd file or folder is in the way; move it aside and start the dashboard again",
    unsupported: "this drive doesn't allow links; patches opened by hand in Pd won't find bopOS",
  };

  function renderLink(link) {
    const row = $id("settings-workspace-link-row");
    if (!row) return;
    row.hidden = !link;
    if (!link) return;
    set("settings-workspace-link", link.target ? `pd → ${link.target}` : "pd");
    set("settings-workspace-link-note", LINK_NOTES[link.state] || link.state, "");
    row.dataset.linkState = link.state;
  }

  function folderNote(name, folder, counted) {
    const parts = [];
    if (folder.flag) parts.push(`from ${folder.flag}`);
    if (name === "host") parts.push(HOST_FILES);
    else if (counted && !counted.exists) parts.push("not there yet");
    else if (counted && counted.count !== null) {
      const [one, many] = FOLDER_NOUNS[name];
      parts.push(`${counted.count} ${counted.count === 1 ? one : many} · ${sizeText(counted.bytes)}`);
    }
    return parts.join(" · ");
  }

  function renderWorkspace() {
    if (!workspace) return;
    set("settings-workspace-location", workspace.location);
    set("settings-workspace-source", sourceText(workspace), "");
    document.querySelectorAll("[data-workspace-folder]").forEach((row) => {
      const name = row.dataset.workspaceFolder;
      const folder = workspace.folders?.[name];
      if (!folder) return;
      row.querySelector("[data-workspace-path]").textContent = folder.shown;
      row.querySelector("[data-workspace-note]").textContent =
        folderNote(name, folder, workspaceSummary?.[name]);
    });
    renderLink(workspace.pd_link);
    const open = $id("settings-workspace-open");
    if (open) open.hidden = !(workspace.can_open && ON_HOST);
  }

  function askWorkspaceSummary() {
    ws.send("workspace_summary", {});
  }

  function render(state) {
    if (!state) return;
    if (state.workspace) {
      workspace = state.workspace;
      const key = JSON.stringify(workspace);
      if (key !== workspaceKey) {
        workspaceKey = key;
        workspaceSummary = null;
        askWorkspaceSummary();
      }
      renderWorkspace();
    }
    const release = state.host_release;
    const hasCount = Number.isInteger(state.host_ahead);
    set("settings-release", release);
    set("settings-release-note", release ? "from the VERSION file" : "no valid VERSION file");
    set("settings-state", state.host_state || "unknown");
    set("settings-state-note", BUILD_NOTES[state.host_state] || BUILD_NOTES.unknown);
    set("settings-ahead", hasCount ? state.host_ahead : null);
    set("settings-ahead-note", hasCount
      ? (state.host_ahead === 0 ? `at the release tag v${release}` : `since the release tag v${release}`)
      : "not counted: no git checkout or no release tag reachable");
    set("settings-hash", state.host_git_rev);
    set("settings-hash-note", state.host_git_rev ? "the commit this dashboard runs from" : "no git checkout");
    set("settings-contract", state.osc_contract_version);
    set("settings-schema", state.storage_schema);
    const lead = $id("event-lead-ms");
    if (lead && document.activeElement !== lead) lead.value = Number(state.event_lead_ms ?? 500);
    if (state.time_server) renderTimeServer(state.time_server);
  }

  function timeStatusText(info) {
    if (info.status === "serving") return `serving on UDP ${info.bound_port}`;
    if (info.status === "error") return `⚠ ${info.error}`;
    return "off";
  }

  let timeServer = null;

  function renderTimeServer(info) {
    timeServer = info;
    const serve = $id("time-serve");
    if (serve) serve.checked = Boolean(info.serve);
    const port = $id("time-port");
    if (port && document.activeElement !== port) port.value = Number(info.port ?? 123);
    const status = $id("time-status");
    if (status) {
      status.textContent = timeStatusText(info);
      status.dataset.status = info.status;
    }
    const smooth = $id("time-smooth");
    if (smooth) smooth.checked = Boolean(info.smooth);
    set("time-smooth-note", info.smooth
      ? "serves the dashboard's own clock, which follows wall time at up to 500 ppm and never jumps"
      : "serves this host's wall clock as it is, steps included", "");
    const gap = gapText(info.gap_ns);
    set("time-gap", gap.value);
    set("time-gap-note", gap.note, "");
  }

  // Served minus wall time, in the largest unit that keeps it readable.
  // At rest it wanders by a few µs (clock granularity and read timing), so
  // anything under 50 µs reads as in step rather than flickering.
  const IN_STEP_NS = 50000;
  function gapText(ns) {
    if (ns === null || ns === undefined) return {value: "—", note: "Smooth clock is off: served time is wall time"};
    const size = Math.abs(ns);
    if (size < IN_STEP_NS) return {value: `${Math.round(size / 1e3)} µs`, note: "in step with wall time"};
    let value;
    if (size < 1e6) value = `${Math.round(size / 1e3)} µs`;
    else if (size < 1e9) value = `${(size / 1e6).toFixed(3)} ms`;
    else value = `${(size / 1e9).toFixed(3)} s`;
    return {value, note: ns < 0 ? "behind wall time, catching up" : "ahead of wall time, easing back"};
  }

  // The gap moves every second; ask for it only while Settings shows.
  function askTimeStatus() {
    const panel = $id("tab-settings");
    if (panel && !panel.hidden && document.visibilityState === "visible") ws.send("time_server_status", {});
  }
  setInterval(askTimeStatus, 1000);

  const lead = $id("event-lead-ms");
  if (lead) {
    lead.addEventListener("change", () => {
      const ms = Math.min(10000, Math.max(0, Math.trunc(Number(lead.value) || 0)));
      lead.value = ms;
      ws.send("set_event_lead", {ms});
    });
  }

  $id("time-serve")?.addEventListener("change", (event) => {
    ws.send("set_time_server", {serve: event.target.checked});
  });
  $id("time-smooth")?.addEventListener("change", (event) => {
    ws.send("set_time_server", {smooth: event.target.checked});
  });
  const timePort = $id("time-port");
  if (timePort) {
    timePort.addEventListener("change", () => {
      const port = Math.trunc(Number(timePort.value));
      if (!(port >= 1 && port <= 65535)) {
        timePort.value = Number(timeServer?.port ?? 123);
        return;
      }
      timePort.value = port;
      ws.send("set_time_server", {port});
    });
  }

  $id("settings-workspace-open")?.addEventListener("click", () => ws.send("open_workspace", {}));

  ws.on("state", render);
  ws.on("time_server_status", renderTimeServer);
  ws.on("workspace_summary", (summary) => {
    workspaceSummary = summary;
    renderWorkspace();
  });
  document.querySelector('[data-tab="settings"]')?.addEventListener("click", () => {
    if (workspace) askWorkspaceSummary();
  });
})();
