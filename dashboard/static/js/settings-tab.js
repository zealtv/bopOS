/* The Settings tab: read-only facts about the dashboard host, from `state`
   (`host_*`, `osc_contract_version`, `storage_schema`), the theme picker (theme.js),
   the workspace (`state.workspace`; counts and sizes from ws `workspace_summary`,
   asked for when the location changes and when the tab opens) and the
   installation's event lead time (`event_lead_ms`, ws `set_event_lead`). */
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
  }

  const lead = $id("event-lead-ms");
  if (lead) {
    lead.addEventListener("change", () => {
      const ms = Math.min(10000, Math.max(0, Math.trunc(Number(lead.value) || 0)));
      lead.value = ms;
      ws.send("set_event_lead", {ms});
    });
  }

  $id("settings-workspace-open")?.addEventListener("click", () => ws.send("open_workspace", {}));

  ws.on("state", render);
  ws.on("workspace_summary", (summary) => {
    workspaceSummary = summary;
    renderWorkspace();
  });
  document.querySelector('[data-tab="settings"]')?.addEventListener("click", () => {
    if (workspace) askWorkspaceSummary();
  });
})();
