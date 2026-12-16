// Patches workspace and the local manifest/audition editor.
function projectPatches() {
  return Array.isArray(installation.patches) ? installation.patches : [];
}
function catalogPatch(name) {
  return (distribution.patches || []).find((item) => item.name === name) || null;
}
function patchEngine(item) {
  const manifest = item?.manifest && typeof item.manifest === "object" ? item.manifest : {};
  return [manifest.engine ?? item?.engine, manifest.entrypoint ?? item?.entrypoint].filter(Boolean).join(" · ");
}
// New Version's suggested name: bump a trailing number (tune-v2 -> tune-v3,
// keeping zero padding), else append -v2; skip names the catalog already has.
function nextVersionName(live, taken) {
  let name = live;
  do {
    const match = /^(.*?)(\d+)$/.exec(name);
    name = match ? `${match[1]}${String(Number(match[2]) + 1).padStart(match[2].length, "0")}` : `${name}-v2`;
  } while (taken.has(name));
  return name;
}
function focusSelectedPatch() {
  requestAnimationFrame(() => ($("#patch-list .patch-item.selected") || $("#patch-filter"))?.focus());
}
function selectPatch(name) {
  if (name === editorPatchChoice) return;
  editorPatchChoice = name;
  manifestDraft = null;
  manifestBaseline = null;
  manifestDirty = false;
  manifestFeedback = "";
  render();
}
function launchEditor(patch) {
  const editor = installation.editor || {},
    mode = installation.supervisor?.mode || "off";
  if (editor.active && editor.patch === patch) {
    if (confirm("Stop Patch edit and return audio control to the Live fleet?")) ws.send("set_edit", { active: false, confirmed: true });
    return;
  }
  if (mode !== "edit") {
    const question =
      mode === "simulate"
        ? `Stop the running Simulation and edit "${patch}"?`
        : `Open "${patch}" in Patch edit? Live fleet devices will not be driven.`;
    if (!confirm(question)) return;
  }
  ws.send("set_edit", { active: true, patch, confirmed: mode !== "edit" });
}
function deployPatch(name) {
  if (
    confirm(
      `Deploy "${name}" as the fleet patch? The dashboard will converge patch bytes, then restart ` +
        `audio engines across online assigned devices.`,
    )
  )
    ws.send("set_fleet_patch", { patch: name, confirmed: true });
}
function patchPushList() {
  const devices = Object.values(installation.devices || {});
  const reasons = devices.map(device => patchPushReason(device) || 'Will receive patch');
  const body = `<ul id="patch-push-list">${devices.map((device, index) =>
    `<li data-push-uid="${esc(device.uid)}"><strong>${esc(Identity.primary(device, installation))}</strong> <span class="dim">${esc(reasons[index])}</span></li>`).join('')}</ul>`;
  // Always a fold, so a long list can be put away above the manifest editor.
  // The summary counts each state; a mixed list starts open so the odd ones
  // out show, until the operator's own choice is stored.
  const counts = new Map();
  reasons.forEach(reason => counts.set(reason, (counts.get(reason) || 0) + 1));
  const total = `${devices.length} ${devices.length === 1 ? 'device' : 'devices'}`;
  const summary = counts.size <= 1 ? [total, ...counts.keys()].join(' · ')
    : [total, ...[...counts].map(([reason, count]) => `${count} ${reason.toLowerCase()}`)].join(' · ');
  return Fold.html({id:'patch.push-targets', title:'Push targets', summary, body, open:counts.size > 1});
}
function renderPatchesTab() {
  const list = $("#patch-list"),
    detail = $("#patch-detail");
  if (!list || !detail) return;
  const live = installation.fleet_patch?.name || "";
  const editor = installation.editor || {},
    editing = installation.supervisor?.mode === "edit";
  const names = projectPatches();
  const filter = $("#patch-filter");
  filter.oninput = () => {
    patchFilter = filter.value;
    renderPatchesTab();
  };
  const needle = patchFilter.trim().toLowerCase();
  const shown = names.filter((name) => !needle || name.toLowerCase().includes(needle));
  list.innerHTML = shown
    .map((name) => {
      const item = catalogPatch(name);
      const note = name === live ? fleetPatchSummary() : item?.valid ? patchEngine(item).split(" · ")[0] : PATCH_BADGE_LABELS.missing;
      return patchRosterRow(name, note, live);
    })
    .join("");
  list.querySelectorAll("[data-patch]").forEach((button) => {
    button.onclick = () => selectPatch(button.dataset.patch);
  });
  $("#refresh-distribution").onclick = () => ws.send("refresh_distribution", {});
  const taken = new Set((distribution.patches || []).map((item) => item.name));
  const newVersion = $("#patch-new-version");
  newVersion.disabled = performanceActive() || !live || !catalogPatch(live)?.valid;
  newVersion.onclick = () => openVersionDialog(live, taken);
  const addable = (distribution.patches || []).filter((item) => item.valid && !names.includes(item.name)).map((item) => item.name);
  const addExisting = $("#patch-add-existing");
  addExisting.disabled = !addable.length;
  addExisting.onclick = () => {
    $("#patch-add-select").innerHTML = addable.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
    $("#patch-add-dialog").showModal();
  };
  $("#patch-add-dialog").onclose = () => {
    const dialog = $("#patch-add-dialog"),
      name = $("#patch-add-select").value;
    if (dialog.returnValue === "add" && name) {
      pendingCreatedPatch = name;
      ws.send("add_project_patch", { patch: name });
    }
  };
  const patch = editorPatchChoice,
    item = catalogPatch(patch);
  if (!patch) {
    detail.innerHTML = `<p class="dim">${esc(fleetPatchSummary())}</p>`;
    return;
  }
  const isLive = patch === live,
    editingThis = editor.active && editor.patch === patch;
  const lastPushed =
    isLive && installation.fleet_patch?.staged_at
      ? new Date(installation.fleet_patch.staged_at * 1000).toLocaleString([], {
          day: "numeric",
          month: "short",
          hour: "2-digit",
          minute: "2-digit",
        })
      : "";
  detail.innerHTML = [
    `<div class="patch-detail-head"><h2>${esc(patch)}${isLive ? ' <span class="patch-live-tag">Live</span>' : ""}</h2>`,
    `<div class="patch-detail-actions">`,
    `<button id="patch-edit" class="${isLive && !editingThis ? 'btn-primary' : ''}">${editingThis ? "Stop Editor" : "Edit"}</button>`,
    `<button id="patch-deploy" class="${!isLive && !editingThis ? 'btn-primary' : ''}">${isLive ? "Push" : "Set Live"}</button>`,
    `</div>`,
    `</div>`,
    !editingThis ? '<p class="dim">Launch this patch in edit mode to change its manifest.</p>' : '',
    `<p class="dim">${
          isLive
            ? "The live fleet runs this patch. Edit and push it in place, or make a New Version."
            : "Not live. Set Live pushes it to the fleet and switches every device to it."
      }</p>
    <dl>`,
    `<dt>Devices</dt>`,
    `<dd>${
      isLive ? `<output id="fleet-patch-summary">${
      esc(fleetPatchSummary())
      }</output>` : live ? `on ${
      esc(live)
      } (live)` : esc(fleetPatchSummary())
      }</dd>${
      lastPushed ? `<dt>Last pushed</dt><dd>${
      esc(lastPushed)
      }</dd>` : ""
      }<dt>Engine</dt>`,
    `<dd>${esc(item?.valid ? patchEngine(item) : PATCH_BADGE_LABELS.missing)}</dd>`,
    `</dl>`,
    patchPushList(),
  ].join("");
  const edit = $("#patch-edit"),
    deploy = $("#patch-deploy");
  edit.disabled = performanceActive() || (!item?.valid && !editingThis);
  edit.onclick = () => launchEditor(patch);
  deploy.disabled = performanceActive() || !item?.valid || editing;
  deploy.onclick = () => deployPatch(patch);
}
function openVersionDialog(live, taken) {
  const dialog = $("#patch-version-dialog"),
    input = $("#patch-version-name"),
    error = $("#patch-version-error"),
    create = $("#patch-version-create");
  dialog.querySelectorAll("[data-patch-version-live]").forEach((node) => {
    node.textContent = live;
  });
  input.value = nextVersionName(live, taken);
  const check = () => {
    const name = input.value.trim();
    const exists = taken.has(name);
    error.textContent = exists ? `Patch '${name}' already exists.` : "";
    create.disabled = !name || exists;
  };
  input.oninput = check;
  check();
  dialog.onclose = () => {
    const name = input.value.trim();
    if (dialog.returnValue === "create" && name && !taken.has(name)) {
      pendingCreatedPatch = name;
      ws.send("new_patch_version", { name });
    }
  };
  dialog.returnValue = "";
  dialog.showModal();
  input.select();
}

const MAX_EVENT_FIELDS = 16;

function manifestSource(editor, patches, patch) {
  const item = patches.find((candidate) => candidate.name === patch) || {};
  const embedded = item.manifest && typeof item.manifest === "object" ? item.manifest : {};
  const current = editor.patch === patch ? editor : {};
  const params = current.declarations || embedded.params || item.params || item.declarations;
  const events = current.events || embedded.events || item.events;
  return {
    engine: current.engine ?? embedded.engine ?? item.engine,
    entrypoint: current.entrypoint ?? embedded.entrypoint ?? item.entrypoint,
    caps: current.caps ?? embedded.caps ?? item.caps ?? [],
    slots: current.slots ?? embedded.slots ?? item.slots ?? [],
    params: Array.isArray(params) ? params : [],
    events: Array.isArray(events) ? events : [],
    controls: manifestControls(current.controls || embedded.controls, params, events),
    io_modules: current.io_modules || embedded.io_modules || [],
    available: Array.isArray(params) || Array.isArray(events) || Boolean(current.engine || embedded.engine || item.engine),
    editable: Boolean(!performanceActive() && editor.active && editor.patch === patch),
  };
}
// One ordered list of parameters and events; an event carries kind "event".
// A manifest still holding the two arrays reads as its events, then its params.
function manifestControls(controls, params, events) {
  if (Array.isArray(controls)) return controls;
  return [...(Array.isArray(events) ? events : []).map((item) => ({ ...item, kind: "event" })),
    ...(Array.isArray(params) ? params : [])];
}
function resetManifestDraft(patch, source) {
  manifestDraft = {
    patch,
    controls: structuredClone(source.controls),
    io_modules: structuredClone(source.io_modules),
  };
  manifestBaseline = structuredClone(manifestDraft);
  manifestDirty = false;
}
function manifestValue(value) {
  if (Array.isArray(value))
    return value.length ? value.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join(", ") : "none";
  return value ?? "—";
}
function paramIdentity(param) {
  const path = Array.isArray(param?.path) ? param.path : [];
  return [...path, param?.name || ""].join("/");
}
function manifestParamsForSave(params) {
  return structuredClone(params).map((param) => {
    if (!Array.isArray(param.path) || !param.path.length) delete param.path;
    if (param.kind === "toggle" || param.kind === "enum") {
      delete param.min;
      delete param.max;
    }
    delete param.group;
    delete param.facilitator;
    return param;
  });
}
function manifestFieldsForSave(fields) {
  return manifestParamsForSave(fields).map((field) => {
    // A blank range or default means "not declared"; the validator then
    // applies the param rules to what remains.
    for (const key of ["min", "max", "default"]) if (field[key] === "") delete field[key];
    if (field.optional !== true) delete field.optional;
    return field;
  });
}
function manifestEventsForSave(events) {
  return events.map((declaration) => {
    const saved = { ...structuredClone(declaration), name: String(declaration.name || "") };
    if (!Array.isArray(saved.path) || !saved.path.length) delete saved.path;
    if (Array.isArray(declaration.path) && declaration.path.length) saved.path = [...declaration.path];
    saved.fields = manifestFieldsForSave(declaration.fields || []);
    saved.dashboard = declaration.dashboard === true;
    return saved;
  });
}
function manifestControlsForSave(controls) {
  return controls.map((control) => (control.kind === "event"
    ? { ...manifestEventsForSave([control])[0], kind: "event" }
    : manifestParamsForSave([control])[0]));
}
function setManifestParamKind(param, kind) {
  param.kind = kind;
  if (kind === "float" || kind === "int") {
    delete param.options;
    if (typeof param.min !== "number") param.min = 0;
    if (typeof param.max !== "number") param.max = 1;
    if (typeof param.default !== "number") param.default = 0;
  } else if (kind === "toggle") {
    delete param.options;
    delete param.min;
    delete param.max;
    param.default = Number(param.default) === 1 ? 1 : 0;
  } else if (kind === "enum") {
    delete param.min;
    delete param.max;
    if (!Array.isArray(param.options) || param.options.length < 2) param.options = ["option 0", "option 1"];
    if (!Number.isInteger(param.default) || param.default < 0 || param.default >= param.options.length) param.default = 0;
  } else {
    delete param.options;
    delete param.min;
    delete param.max;
    if (typeof param.default !== "string") param.default = "";
  }
}
// ---- The address list's rows  --------
// An entry's whole address is typed in one field, and namespaces follow from
// what is typed. Every row, heading and column head shares one grid with named
// lines (manifest-editor.css), so a cell places itself by its class and a row
// that lacks a cell leaves the others where they are.
const PARAM_KINDS = ['float', 'int', 'toggle', 'enum', 'text'];
let manifestFocus = null;
function manifestCell(field, value, editable, { type = 'text', check = false, options = null, placeholder = '', label = null } = {}) {
  const classes = `manifest-cell manifest-c-${field}${check ? ' manifest-check' : ''}`;
  if (!editable) return `<span class="${classes} manifest-value" data-value-field="${field}">${esc(check ? (value ? 'yes' : '') : value ?? '')}</span>`;
  const control = options
    ? `<select data-manifest-field="${field}">${options.map(v => `<option${v === value ? ' selected' : ''}>${esc(v)}</option>`).join('')}</select>`
    : `<input data-manifest-field="${field}" type="${check ? 'checkbox' : type}" ${check ? (value ? 'checked' : '') : `value="${esc(value ?? '')}"`} ${type === 'number' ? 'step="any"' : ''} placeholder="${esc(placeholder)}" autocomplete="off">`;
  return `<label class="${classes}"><span class="manifest-label">${esc(label || (field === 'dashboard' ? 'Remote' : field))}</span>${control}</label>`;
}
function manifestRemove(attr, index, label) {
  return `<button ${attr}="${index}" class="btn-quiet manifest-remove" aria-label="${esc(label)}" ${Tip.attrs(label, {control:true})}>✕</button>`;
}
function manifestHandle(kind, index, label, eventIndex) {
  return `<button type="button" class="btn-quiet manifest-drag-handle" data-manifest-drag="${kind}" data-manifest-drag-index="${index}" ${eventIndex == null ? '' : `data-manifest-drag-event="${eventIndex}"`} aria-label="${esc(label)}" ${Tip.attrs(label, {control:true})}></button>`;
}
// The plane mark: the letter the explicit address carries.
function manifestMark(kind) {
  const event = kind === 'event';
  return `<span class="manifest-c-mark manifest-plane manifest-plane-${event ? 'e' : 'p'}" ${Tip.attrs(event
    ? 'Event: fires once. Its explicit address has /e/.' : 'Parameter: holds a value. Its explicit address has /p/.')}>${event ? 'e' : 'p'}</span>`;
}
// An entry's address. Read-only, the parent path is dimmed and the name takes
// the name weight. Editing, the whole address is one typed field.
function manifestDescriptionTip(item, editable) {
  return item.description ? (editable ? `data-tip="${esc(item.description)}"` : Tip.attrs(item.description)) : '';
}
function manifestDescriptionCell(item, editable, field = false) {
  if (!editable) return '';
  const identity = field ? `field ${item.name || 'unnamed field'}` : paramIdentity(item) || `unnamed ${item.kind === 'event' ? 'event' : 'parameter'}`;
  return `<span class="manifest-c-desc"><button type="button" class="btn-quiet manifest-desc-edit" data-edit-description ${item.description ? 'data-has-description' : ''} aria-label="Edit description of ${esc(identity)}" ${Tip.attrs(item.description || 'Add a description', {control:true})}>edit</button></span>`;
}
function manifestNameCell(item, editable) {
  const path = (item.path || []).join('/'), prefix = path ? `${path}/` : '';
  const parent = prefix ? `<span class="manifest-name-parent">${esc(prefix)}</span>` : '';
  if (!editable) return `<div class="manifest-c-name manifest-name" ${manifestDescriptionTip(item, editable)}>${parent}<span class="manifest-name-own" data-value-field="name">${esc(item.name)}</span></div>`;
  return `<label class="manifest-c-name manifest-name" ${manifestDescriptionTip(item, editable)}><span class="manifest-label">address</span><input data-manifest-field="address" value="${esc(prefix + (item.name || ''))}" placeholder="namespace/name" autocomplete="off" spellcheck="false"></label>`;
}
function manifestRangeCells(param, editable) {
  const kind = param.kind || 'float', numeric = kind === 'float' || kind === 'int';
  const options = kind !== 'enum' ? '' : editable
    ? `<label class="manifest-options"><span class="manifest-label">options, one per line</span><textarea data-manifest-field="options" rows="3" placeholder="one option per line">${esc((param.options || []).join('\n'))}</textarea></label>`
    : `<span class="manifest-options">${esc((param.options || []).map((option, i) => `${i} ${option}`).join(' · '))}</span>`;
  return (numeric ? manifestCell('min', param.min, editable, {type:'number'}) + manifestCell('max', param.max, editable, {type:'number'}) : options)
    + manifestCell('default', param.default, editable, {type:kind === 'text' ? 'text' : 'number'});
}
function manifestRowActions(index, noun) {
  return `<span class="manifest-c-act manifest-actions">${manifestRemove('data-remove-control', index, `Remove ${noun}`)}</span>`;
}
function paramManifestRow(param, index, editable) {
  return `<div class="manifest-row manifest-grid manifest-param" data-control-index="${index}">
    ${editable ? manifestHandle('controls', index, `Drag parameter ${paramIdentity(param) || index + 1}`) : ''}
    ${manifestMark(param.kind)}${manifestNameCell(param, editable)}
    ${manifestCell('kind', param.kind || 'float', editable, {options:PARAM_KINDS})}${manifestRangeCells(param, editable)}
    ${manifestDescriptionCell(param, editable)}${manifestCell('dashboard', param.dashboard === true, editable, {check:true})}
    ${editable ? manifestRowActions(index, 'parameter') : ''}
  </div>`;
}
// A field is an argument: its position leads its name, and it sits one step
// inside its event, in the event's own columns.
function eventFieldRow(field, eventIndex, index, editable) {
  const name = editable
    ? `<label class="manifest-c-name manifest-name" ${manifestDescriptionTip(field, editable)}><span class="manifest-arg-pos">${index}</span><span class="manifest-label">field name</span><input data-manifest-field="name" value="${esc(field.name || '')}" placeholder="field" autocomplete="off" spellcheck="false"></label>`
    : `<div class="manifest-c-name manifest-name" ${manifestDescriptionTip(field, editable)}><span class="manifest-arg-pos">${index}</span><span class="manifest-name-own">${esc(field.name)}</span></div>`;
  const optional = editable
    ? `<label class="manifest-c-dashboard manifest-optional"><input data-manifest-field="optional" type="checkbox"${field.optional === true ? ' checked' : ''}>optional</label>`
    : `<span class="manifest-c-dashboard manifest-value">${field.optional === true ? 'optional' : ''}</span>`;
  return `<div class="manifest-row manifest-grid manifest-field" data-field-index="${index}">
    ${editable ? manifestHandle('fields', index, `Drag field ${field.name || index + 1}`, eventIndex) : ''}
    ${name}${manifestCell('kind', field.kind || 'float', editable, {options:PARAM_KINDS})}${manifestRangeCells(field, editable)}${manifestDescriptionCell(field, editable, true)}${optional}
    ${editable ? `<span class="manifest-c-act manifest-actions">${manifestRemove('data-remove-field', index, 'Remove field')}</span>` : ''}
  </div>`;
}
function manifestTableHead(labels, klass = '') {
  return `<div class="manifest-table-head ${klass}"><span></span>${labels.map(l => `<span>${esc(l)}</span>`).join('')}<span></span></div>`;
}
function manifestControlsHead(editable) {
  const cells = [['name', 'address'], ['kind', 'kind'], ['min', 'min'],
    ['max', 'max'], ['default', 'default'], ...(editable ? [['desc', 'desc.']] : []), ['dashboard', 'Remote']];
  return `<div class="manifest-table-head manifest-grid">${cells.map(([key, label]) => `<span class="manifest-c-${key}">${label}</span>`).join('')}</div>`;
}
const manifestFieldsKey = (declaration) => `bopos-fold:manifest.fields.${editorPatchChoice}.${paramIdentity(declaration)}`;
function manifestFieldsOpen(declaration) {
  try { return localStorage.getItem(manifestFieldsKey(declaration)) === '1'; } catch (_) { return false; }
}
// An event's row reads as its message: the name, then its fields in the order
// they are sent, optional ones in brackets. The signature opens the fields.
function eventManifestRow(declaration, index, editable) {
  const fields = Array.isArray(declaration.fields) ? declaration.fields : [];
  const open = fields.length > 0 && manifestFieldsOpen(declaration);
  const signature = fields.map((field) => (field.optional ? `[${field.name || '?'}]` : field.name || '?')).join(' ');
  const summary = fields.length
    ? `<button type="button" class="btn-quiet manifest-fields-toggle" data-fields-toggle="${index}" aria-expanded="${open}" aria-label="Fields for ${esc(paramIdentity(declaration) || 'unnamed event')}">${esc(signature)}</button>`
    : `<span class="manifest-no-fields">no fields</span>`;
  const add = editable && (open || !fields.length)
    ? `<button type="button" class="btn-quiet manifest-add-field" data-add-field="${index}" ${fields.length >= MAX_EVENT_FIELDS ? 'disabled' : ''}>✛ field</button>` : '';
  return `<div class="manifest-row manifest-grid manifest-event" data-control-index="${index}">
    ${editable ? manifestHandle('controls', index, `Drag event ${paramIdentity(declaration) || index + 1}`) : ''}
    ${manifestMark('event')}${manifestNameCell(declaration, editable)}
    <span class="manifest-c-kind manifest-kind-event">event</span>
    <div class="manifest-c-fields">${summary}${add}</div>
    ${manifestDescriptionCell(declaration, editable)}${manifestCell('dashboard', declaration.dashboard === true, editable, {check:true})}
    ${editable ? manifestRowActions(index, 'event') : ''}
    ${open ? `<div class="manifest-field-table">${fields.map((f, i) => eventFieldRow(f, index, i, editable)).join('')}</div>` : ''}
  </div>`;
}
// The address tree. Parameters and events share one ordered
// list; a node holds the entries declared at its path, then its sub-nodes, each
// in the order it first appears. `leaves` are indices into that list.
function manifestTree(controls) {
  const root = { name: '', path: [], leaves: [], nodes: [], byName: new Map() };
  controls.forEach((item, index) => {
    let node = root;
    for (const segment of Array.isArray(item.path) ? item.path : []) {
      if (!node.byName.has(segment)) {
        const child = { name: segment, path: [...node.path, segment], leaves: [], nodes: [], byName: new Map() };
        node.byName.set(segment, child);
        node.nodes.push(child);
      }
      node = node.byName.get(segment);
    }
    node.leaves.push(index);
  });
  return root;
}
function manifestTreeNode(tree, path) {
  return path.reduce((node, segment) => node?.byName.get(segment), tree);
}
// The stored order is the tree read top to bottom.
function manifestTreeOrder(node) {
  return [...node.leaves, ...node.nodes.flatMap(manifestTreeOrder)];
}
function manifestRetree(tree) {
  manifestDraft.controls = manifestTreeOrder(tree).map((index) => manifestDraft.controls[index]);
}
// An entry that changes namespace joins it at its end. Last in the list, it is
// its node's last entry, and a namespace it creates is its parent's last
// sub-node; nothing else changes place.
function manifestRefile(control) {
  const controls = manifestDraft.controls;
  controls.push(...controls.splice(controls.indexOf(control), 1));
  manifestRetree(manifestTree(controls));
}
// A namespace heading is a label that follows from the addresses typed under
// it: its parent path dimmed, its own segment in the name weight, a closing
// slash. Its grip drags the block; its buttons start a row with the namespace
// already typed.
function manifestNodeHtml(node, editable) {
  const controls = manifestDraft.controls, path = node.path.join('/'), depth = node.path.length;
  const rows = node.leaves.map((index) => (controls[index].kind === 'event'
    ? eventManifestRow : paramManifestRow)(controls[index], index, editable)).join('');
  const parent = node.path.slice(0, -1).join('/');
  const button = (kind, label) => `<button type="button" class="btn-quiet" data-add-control="${kind}" data-node-path="${esc(path)}">✛ ${label}</button>`;
  const add = editable ? `<span class="manifest-node-actions">${button('param', 'parameter')}${button('event', 'event')}</span>` : '';
  const head = depth ? `<div class="manifest-path manifest-grid">
      ${editable ? manifestHandle('nodes', 0, `Drag ${path} and everything under it`) : ''}
      <span class="manifest-path-label">${parent ? `<span class="manifest-name-parent">${esc(parent)}/</span>` : ''}<span class="manifest-name-own">${esc(node.name)}</span><span class="manifest-name-parent">/</span></span>${add}</div>` : '';
  return `<div class="manifest-node" data-node-path="${esc(path)}" style="--depth:${depth}">${head}
    <div class="manifest-node-leaves">${rows}</div>
    <div class="manifest-node-kids">${node.nodes.map((child) => manifestNodeHtml(child, editable)).join('')}</div></div>`;
}
function openManifestDescription(button, source) {
  const controlIndex = Number(button.closest('[data-control-index]').dataset.controlIndex);
  const fieldIndex = button.closest('.manifest-field')?.dataset.fieldIndex;
  const draft = manifestDraft, control = draft.controls[controlIndex];
  const declaration = fieldIndex == null ? control : control.fields[Number(fieldIndex)];
  const identity = paramIdentity(control) || `unnamed ${control.kind === 'event' ? 'event' : 'parameter'}`;
  const dialog = $('#manifest-description-dialog'), input = $('#manifest-description-text');
  const subject = $('#manifest-description-of');
  subject.textContent = fieldIndex == null ? `${control.kind === 'event' ? 'Event' : 'Parameter'} `
    : `Field ${fieldIndex} ${declaration.name || 'unnamed field'} of event `;
  const address = document.createElement('code');
  address.textContent = identity;
  subject.append(address);
  input.value = declaration.description || '';
  const update = () => {
    input.value = input.value.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ');
    $('#manifest-description-count').textContent = `${input.value.length} / 200`;
    $('#manifest-description-clear').disabled = !input.value;
  };
  input.oninput = update;
  input.onkeydown = (event) => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      dialog.close('done');
    }
  };
  $('#manifest-description-clear').onclick = () => { input.value = ''; update(); input.focus(); };
  dialog.onclick = (event) => {
    const rect = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right
      || event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close('cancel');
  };
  dialog.onclose = () => {
    if (dialog.returnValue !== 'done' || manifestDraft !== draft
      || !$('#manifest-editor').classList.contains('manifest-editable')) return;
    const value = input.value.trim();
    if (value === (declaration.description || '')) return;
    if (value) declaration.description = value;
    else delete declaration.description;
    manifestDirty = true;
    manifestFocus = `[data-control-index="${controlIndex}"] ${fieldIndex == null ? '> .manifest-c-desc' : `.manifest-field[data-field-index="${fieldIndex}"] > .manifest-c-desc`} > [data-edit-description]`;
    renderManifestEditor(source);
  };
  update();
  dialog.returnValue = '';
  dialog.showModal();
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}
function bindManifestEditor(source) {
  document.querySelectorAll('#manifest-controls [data-edit-description]').forEach((button) => {
    button.onclick = () => openManifestDescription(button, source);
  });
  document.querySelectorAll(".manifest-io").forEach((row) => {
    const index = Number(row.dataset.ioIndex);
    row.querySelectorAll("[data-io-field]").forEach((input) => {
      input.oninput = input.onchange = () => {
        manifestDraft.io_modules[index][input.dataset.ioField] = input.type === "checkbox" ? input.checked : input.value;
        manifestDirty = true;
      };
    });
    if (!row.querySelector('[data-remove-io]')) return;
    row.querySelector("[data-remove-io]").onclick = () => {
      manifestDraft.io_modules.splice(index, 1);
      manifestDirty = true;
      renderManifestEditor(source);
    };
  });
  // A param row and an event field row edit the same declaration shape, so
  // they share one binding; `target` finds the object a row edits.
  const bindDeclarationRow = (row, target, owns) => {
    row.querySelectorAll("[data-manifest-field]").forEach((input) => {
      if (!owns(input)) return;
      const update = () => {
        const declaration = target();
        const field = input.dataset.manifestField;
        if (field === "kind") {
          setManifestParamKind(declaration, input.value);
          manifestDirty = true;
          renderManifestEditor(source);
          return;
        }
        if (field === "address") {
          const segments = input.value.split("/");
          declaration.name = segments.pop();
          declaration.path = segments;
        } else if (field === "options") {
          declaration[field] = input.value.split("\n");
        } else if (input.type === "checkbox") {
          declaration[field] = input.checked;
        } else if (input.type === "number") {
          declaration[field] = input.value === "" ? "" : Number(input.value);
        } else {
          declaration[field] = input.value;
        }
        manifestDirty = true;
      };
      input.oninput = update;
      // A typed address files its entry once the edit is committed: the
      // entry joins the namespace it names, at that namespace's end.
      input.onchange = input.dataset.manifestField !== "address" ? update : () => {
        update();
        const declaration = target();
        declaration.path = declaration.path.map((segment) => segment.trim()).filter(Boolean);
        input.value = paramIdentity(declaration);
        if (declaration.path.join("/") !== (row.closest(".manifest-node")?.dataset.nodePath || "")) {
          manifestRefile(declaration);
          renderManifestEditor(source);
        }
        // A rename stays in this row. Replacing it on blur would remove the
        // adjacent button before the click that committed the edit can fire.
      };
    });
  };
  document.querySelectorAll("#manifest-controls [data-control-index]").forEach((row) => {
    const index = Number(row.dataset.controlIndex);
    bindDeclarationRow(row, () => manifestDraft.controls[index], (input) => input.closest(".manifest-row") === row);
    row.querySelectorAll(".manifest-field").forEach((fieldRow) => {
      const fieldIndex = Number(fieldRow.dataset.fieldIndex);
      bindDeclarationRow(fieldRow, () => manifestDraft.controls[index].fields[fieldIndex], () => true);
    });
  });
  document.querySelectorAll("[data-add-field]").forEach(
    (button) =>
      (button.onclick = () => {
        const declaration = manifestDraft.controls[Number(button.dataset.addField)];
        declaration.fields = Array.isArray(declaration.fields) ? declaration.fields : [];
        if (declaration.fields.length >= MAX_EVENT_FIELDS) return;
        try { localStorage.setItem(`bopos-fold:manifest.fields.${editorPatchChoice}.${paramIdentity(declaration)}`, '1'); } catch (_) { /* storage is optional */ }
        declaration.fields.push({ name: "", kind: "float", min: 0, max: 1, default: 0, optional: false });
        manifestDirty = true;
        renderManifestEditor(source);
      }),
  );
  document.querySelectorAll("[data-remove-field]").forEach(
    (button) =>
      (button.onclick = () => {
        const index = Number(button.closest(".manifest-event").dataset.controlIndex);
        manifestDraft.controls[index].fields.splice(Number(button.dataset.removeField), 1);
        manifestDirty = true;
        renderManifestEditor(source);
      }),
  );
  document.querySelectorAll("[data-remove-control]").forEach(
    (button) =>
      (button.onclick = () => {
        const index = Number(button.dataset.removeControl), control = manifestDraft.controls[index];
        if (
          control.kind !== "event" &&
          !confirm(
            `Remove parameter "${paramIdentity(control) || "unnamed"}"? Engine routes do not change automatically; update the corresponding route in the patch.`,
          )
        )
          return;
        manifestDraft.controls.splice(index, 1);
        manifestDirty = true;
        renderManifestEditor(source);
      }),
  );
  document.querySelectorAll("[data-add-control]").forEach(
    (button) => (button.onclick = () => addManifestControl(source, button.dataset.addControl, button.dataset.nodePath)),
  );
  // An event's signature opens and closes its fields, in the editor and read-only.
  document.querySelectorAll("[data-fields-toggle]").forEach((button) => {
    button.onclick = () => {
      const key = manifestFieldsKey(manifestDraft.controls[Number(button.dataset.fieldsToggle)]);
      try { localStorage.setItem(key, localStorage.getItem(key) === '1' ? '0' : '1'); } catch (_) { /* storage is optional */ }
      renderManifestEditor(source);
    };
  });
  bindManifestReorder(source);
}
// A new entry lands at the end of its namespace, its address field focused
// with the namespace already typed.
function addManifestControl(source, kind, nodePath) {
  const path = nodePath ? nodePath.split("/") : [];
  document.querySelector('[data-fold="manifest.controls"]').open = true;
  const added = kind === "event"
    ? { path, name: "", kind: "event", fields: [], dashboard: false }
    : { path, name: "", kind: "float", min: 0, max: 1, default: 0, dashboard: false };
  manifestDraft.controls.push(added);
  manifestRetree(manifestTree(manifestDraft.controls));
  manifestDirty = true;
  manifestFocus = `[data-control-index="${manifestDraft.controls.indexOf(added)}"] > .manifest-name input`;
  renderManifestEditor(source);
}
function clearManifestDropMarkers() {
  document.querySelectorAll(".manifest-drop-before,.manifest-drop-after").forEach((row) => {
    row.classList.remove("manifest-drop-before", "manifest-drop-after");
  });
}
// An entry reorders among its node's own entries, a node among its parent's
// sub-nodes, a field among its event's fields: `scope` is that sibling set's
// container, and nothing outside it is a drop position.
function manifestDragScope(drag) {
  if (drag.kind === "fields") return drag.row.closest(".manifest-field-table");
  return drag.kind === "nodes" ? drag.row.closest(".manifest-node").parentElement : drag.row.parentElement;
}
function manifestDragSiblings(drag) {
  const moving = drag.kind === "nodes" ? drag.row.closest(".manifest-node") : drag.row;
  const selector = drag.kind === "nodes" ? ":scope > .manifest-node" : ":scope > .manifest-row";
  return { moving, all: [...drag.scope.querySelectorAll(selector)] };
}
function manifestDropAt(drag, clientY) {
  const bounds = drag.scope.getBoundingClientRect();
  clearManifestDropMarkers();
  if (clientY < bounds.top || clientY > bounds.bottom) return null;
  const { moving, all } = manifestDragSiblings(drag);
  const rows = all.filter((row) => row !== moving);
  let index = 0,
    next = null;
  for (const row of rows) {
    const rowBounds = row.getBoundingClientRect();
    if (clientY < rowBounds.top + rowBounds.height / 2) {
      next = row;
      break;
    }
    index += 1;
  }
  if (next) next.classList.add("manifest-drop-before");
  else if (rows.length) rows[rows.length - 1].classList.add("manifest-drop-after");
  return index;
}
function finishManifestDrag(event, commit, source) {
  if (!manifestDrag || event.pointerId !== manifestDrag.pointerId) return;
  const drag = manifestDrag;
  manifestDrag = null;
  if (drag.handle.hasPointerCapture?.(event.pointerId)) drag.handle.releasePointerCapture(event.pointerId);
  document.querySelectorAll(".manifest-dragging,.manifest-drag-scope").forEach((el) =>
    el.classList.remove("manifest-dragging", "manifest-drag-scope"));
  $("#manifest-editor")?.classList.remove("manifest-drag-active");
  clearManifestDropMarkers();
  if (commit && drag.active && drag.drop !== null) {
    const move = (items) => {
      const [item] = items.splice(drag.from, 1);
      items.splice(drag.drop, 0, item);
    };
    if (drag.kind === "fields") move(manifestDraft.controls[drag.eventIndex].fields);
    else {
      const tree = manifestTree(manifestDraft.controls);
      const node = manifestTreeNode(tree, drag.kind === "nodes" ? drag.path.slice(0, -1) : drag.path);
      move(drag.kind === "nodes" ? node.nodes : node.leaves);
      manifestRetree(tree);
    }
    if (drag.drop !== drag.from) manifestDirty = true;
    renderManifestEditor(source);
  }
  if (drag.active) event.preventDefault();
}
function bindManifestReorder(source) {
  const panel = $("#manifest-editor");
  if (!panel) return;
  panel.onpointerdown = (event) => {
    if (event.button !== 0 || manifestDrag) return;
    const handle = event.target.closest("[data-manifest-drag]");
    if (!handle || handle.disabled) return;
    const kind = handle.dataset.manifestDrag;
    const nodePath = handle.closest(".manifest-node")?.dataset.nodePath || "";
    manifestDrag = {
      pointerId: event.pointerId,
      kind,
      eventIndex: Number(handle.dataset.manifestDragEvent),
      path: nodePath ? nodePath.split("/") : [],
      handle,
      row: handle.closest(".manifest-row,.manifest-path"),
      startX: event.clientX,
      startY: event.clientY,
      active: false,
      drop: null,
    };
    handle.focus();
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  };
  panel.onpointermove = (event) => {
    if (!manifestDrag || event.pointerId !== manifestDrag.pointerId) return;
    const distance = Math.hypot(event.clientX - manifestDrag.startX, event.clientY - manifestDrag.startY);
    if (!manifestDrag.active && distance < 7) return;
    if (!manifestDrag.active) {
      manifestDrag.active = true;
      manifestDrag.scope = manifestDragScope(manifestDrag);
      const { moving, all } = manifestDragSiblings(manifestDrag);
      manifestDrag.from = all.indexOf(moving);
      moving.classList.add("manifest-dragging");
      manifestDrag.scope.classList.add("manifest-drag-scope");
      panel.classList.add("manifest-drag-active");
    }
    if (event.clientY < 70) window.scrollBy(0, -14);
    else if (event.clientY > window.innerHeight - 70) window.scrollBy(0, 14);
    manifestDrag.drop = manifestDropAt(manifestDrag, event.clientY);
    event.preventDefault();
  };
  panel.onpointerup = (event) => finishManifestDrag(event, true, source);
  panel.onpointercancel = (event) => finishManifestDrag(event, false, source);
}
function renderManifestEditor(source) {
  const panel = $("#manifest-editor");
  if (!panel) return;
  const patch = editorPatchChoice;
  panel.hidden = !patch;
  if (!patch) return;
  if (
    !manifestDraft ||
    manifestDraft.patch !== patch ||
    (!manifestDirty &&
      JSON.stringify({ controls: source.controls, io_modules: source.io_modules }) !==
        JSON.stringify({ controls: manifestDraft.controls, io_modules: manifestDraft.io_modules }))
  ) {
    resetManifestDraft(patch, source);
  }
  $("#manifest-readonly").innerHTML =
    `<dl><dt>Engine</dt><dd>${
      esc(manifestValue(source.engine))
      }</dd><dt>Entrypoint</dt><dd>${
      esc(manifestValue(source.entrypoint))
      }</dd><dt>Capabilities</dt><dd>${
      esc(manifestValue(source.caps))
      }</dd><dt>Asset slots</dt><dd>${
      esc(manifestValue(source.slots))
      }</dd></dl>`;
  const editable = source.editable;
  panel.classList.toggle('manifest-editable', editable);
  for (const id of ['manifest-save', 'manifest-add-event', 'manifest-add-param', 'manifest-add-io']) {
    document.getElementById(id).hidden = !editable;
  }
  $('#manifest-controls').innerHTML = manifestDraft.controls.length
    ? manifestControlsHead(editable) + manifestNodeHtml(manifestTree(manifestDraft.controls), editable)
    : '<p class="dim">No parameters or events declared.</p>';
  $('#manifest-io').innerHTML = manifestDraft.io_modules.length
    ? manifestTableHead(['Name','Type','Address','Optional'], 'manifest-io-head') + manifestDraft.io_modules.map((module, index) => {
      if (!editable) return `<div class="manifest-row manifest-io" data-io-index="${index}"><span></span>${['name','type','address'].map(k => `<span>${esc(module[k])}</span>`).join('')}<span>${String(Boolean(module.optional))}</span><span></span></div>`;
      return `<div class="manifest-row manifest-io" data-io-index="${index}"><span></span>
        <label><span class="manifest-label">Name</span><input data-io-field="name" value="${esc(module.name)}"></label>
        <label><span class="manifest-label">Type</span><select data-io-field="type">${Object.keys(installation.io_types || {}).map(t => `<option${module.type === t ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select></label>
        <label><span class="manifest-label">Address</span><input data-io-field="address" value="${esc(module.address)}" placeholder="0x48"></label>
        <label class="manifest-check"><span class="manifest-label">Optional</span><input data-io-field="optional" type="checkbox"${module.optional ? ' checked' : ''}></label>
        ${manifestRemove('data-remove-io', index, 'Remove IO module')}</div>`;
    }).join('') : '<p class="dim">No IO modules declared.</p>';
  const events = manifestDraft.controls.filter((control) => control.kind === 'event').length;
  const params = manifestDraft.controls.length - events;
  Fold.set('manifest.controls', {summary: `${params} parameter${params === 1 ? '' : 's'} · ${events} event${events === 1 ? '' : 's'}`});
  Fold.set('manifest.io', {summary: `${manifestDraft.io_modules.length} IO module${manifestDraft.io_modules.length === 1 ? '' : 's'}`});
  const addIO = $("#manifest-add-io");
  addIO.disabled = !source.editable;
  addIO.onclick = () => {
    document.querySelector('[data-fold="manifest.io"]').open = true;
    manifestDraft.io_modules.push({ name: "", type: "ads1115", address: "0x48", optional: false });
    manifestDirty = true;
    renderManifestEditor(source);
  };
  $("#manifest-feedback").textContent =
    manifestFeedback ||
    (source.editable
      ? "Path/name changes create a new OSC identity; engine routes never change automatically."
      : "");
  const addParam = $("#manifest-add-param"),
    addEvent = $("#manifest-add-event");
  addParam.disabled = !source.editable;
  addEvent.disabled = !source.editable;
  addParam.onclick = () => addManifestControl(source, "param", "");
  addEvent.onclick = () => addManifestControl(source, "event", "");
  const save = $("#manifest-save");
  save.disabled = !source.available || !source.editable;
  save.title = !source.available
    ? "Manifest data is not available for this patch."
    : !source.editable
      ? "Launch this patch in the editor before saving."
      : "";
  save.onclick = () => {
    const identities = (controls) => (controls || []).filter((control) => control.kind !== "event").map(paramIdentity);
    const before = identities(manifestBaseline?.controls);
    const after = identities(manifestDraft.controls);
    const changed = before.filter((identity) => identity && !after.includes(identity));
    if (
      changed.length &&
      !confirm(
        `Save parameter move/rename/removal (${changed.map((item) => `/p/${item}`).join(", ")})? Engine routes do not follow manifest changes.`,
      )
    )
      return;
    manifestFeedback = "Saving manifest…";
    ws.send("save_patch_manifest", {
      patch,
      controls: manifestControlsForSave(manifestDraft.controls),
      io_modules: structuredClone(manifestDraft.io_modules),
    });
    save.blur();
    $("#manifest-feedback").textContent = manifestFeedback;
  };
  bindManifestEditor(source);
  if (!source.editable)
    panel.querySelectorAll("input,select,textarea,button:not(.manifest-fields-toggle)").forEach((control) => {
      control.disabled = true;
    });
  if (manifestFocus) {
    const field = panel.querySelector(manifestFocus);
    manifestFocus = null;
    if (field) {
      field.focus();
      // An address prefilled with its namespace continues from its end.
      field.setSelectionRange?.(field.value.length, field.value.length);
    }
  }
}

function canonicalRemoteCommands(value) {
  const selected = new Set(Array.isArray(value) ? value : []);
  return REMOTE_COMMANDS.filter((command) => selected.has(command));
}
function sameRemoteCommands(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}
// Remote device commands save on click (mockup 1): each change sends the
// whole selection; the checkboxes follow the project state again once it
// reflects the last selection sent.
function renderRemoteCommandEditor() {
  const current = canonicalRemoteCommands(installation.facilitator_commands);
  if (remoteCommandSaving && sameRemoteCommands(current, remoteCommandDraft)) {
    remoteCommandSaving = false;
    remoteCommandFeedback = "Saved project setting.";
  }
  if (!remoteCommandSaving) remoteCommandDraft = [...current];
  document.querySelectorAll("[data-remote-command]").forEach((input) => {
    input.checked = remoteCommandDraft.includes(input.dataset.remoteCommand);
    input.onchange = () => {
      remoteCommandDraft = REMOTE_COMMANDS.filter((command) => {
        const option = document.querySelector(`[data-remote-command="${command}"]`);
        return option?.checked;
      });
      remoteCommandSaving = true;
      remoteCommandFeedback = "Saving project setting…";
      ws.send("set_facilitator_commands", { commands: [...remoteCommandDraft] });
      renderRemoteCommandEditor();
    };
  });
  $("#remote-command-feedback").textContent = remoteCommandFeedback;
}

function renderEditorPreview(editor) {
  Spatial.renderEditor(editor, ws);
  const free = $("#editor-event-identity"),
    fire = $("#editor-event-fire");
  if (!free || !fire || !editor.active) return;
  const send = (identity, elements = []) => {
    if (!identity) return;
    ws.send("fire_editor_event", { identity, elements });
    $("#editor-event-status").value = `Firing ${identity}…`;
  };
  fire.onclick = () => send(free.value.trim());
  free.onkeydown = (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      fire.click();
    }
  };
}
function renderEditor() {
  renderRemoteCommandEditor();
  $("#editor-panel").hidden = performanceActive();
  if (performanceActive()) {
    for (const selector of ["#patch-version-dialog", "#patch-add-dialog"]) {
      const dialog = $(selector);
      if (dialog?.open) dialog.close("cancel");
    }
  }
  const editor = installation.editor || { active: false, status: "off", declarations: [], params: {} };
  const patches = (distribution.patches || []).filter((item) => item.valid);
  // The Patches list is the picker: keep a chosen patch while it is the
  // project's (or the one being edited); otherwise the edited one, the Patch,
  // or the first of the project's patches.
  const names = projectPatches();
  const selectable = (name) => name && (names.includes(name) || name === editor.patch);
  // A patch just created, versioned or added is selected once it is both in
  // the catalog and the project's.
  if (pendingCreatedPatch && names.includes(pendingCreatedPatch) && patches.some((item) => item.name === pendingCreatedPatch)) {
    editorPatchChoice = pendingCreatedPatch;
    pendingCreatedPatch = null;
    manifestDraft = null;
    manifestBaseline = null;
    manifestDirty = false;
  }
  if (!selectable(editorPatchChoice)) {
    editorPatchChoice = [editor.active ? editor.patch : null, installation.fleet_patch?.name, names[0]].find(selectable) || null;
  }
  const newPatch = $("#editor-new-patch");
  newPatch.disabled = performanceActive();
  newPatch.onclick = () => {
    const name = prompt("New patch name (letters, numbers, . _ or -):", "")?.trim();
    if (!name) return;
    manifestFeedback = `Creating ${name}…`;
    ws.send("create_patch", { name });
    renderEditor();
  };
  $("#editor-status").textContent = editor.active ? `${editor.status || "running"} · ${editor.patch}` : editor.status || "off";
  const closed = editor.active && editor.engine_alive != null && Number(editor.engine_alive) === 0;
  const engineNote = $("#editor-engine-note");
  engineNote.hidden = !editor.active;
  engineNote.textContent = !editor.active
    ? ""
    : closed
      ? "Engine closed. It will stay closed until you explicitly relaunch it."
      : editor.engine === "pd"
        ? "PD is open for live editing."
        : "Runtime controls are live; GUI editing is PD-only in v1.";
  const actions = $("#editor-session-actions");
  actions.innerHTML = editor.active && closed ? `<button id="editor-relaunch">Relaunch</button>` : "";
  $("#editor-relaunch")?.addEventListener("click", () => ws.send("relaunch_edit", {}));
  const focused = document.activeElement;
  const source = manifestSource(editor, patches, editorPatchChoice);
  if (!manifestDrag && !$("#manifest-editor").contains(focused)) renderManifestEditor(source);
  renderEditorPreview(editor);
  if ((interacting || focused?.matches?.('input[type="text"], input[type="number"], select')) && $("#editor-panel").contains(focused))
    return;
  const declarations = editorControlDeclarations(editor);
  const editorMember = {
    id: 0,
    automation_key: "editor",
    params: editor.params || {},
  };
  const editorParams = $("#editor-params");
  editorSurface.repaint(editorParams, editor.active ? editorControlsMarkup(declarations, editorMember) : "",
    () => editorSurface.bind(editorParams));
  const editorMaster = $("#editor-master");
  if (editorMaster) {
    editorMaster.oninput = () => {
      master = Number(editorMaster.value);
      editorMaster.previousElementSibling.value = Math.round(master * 100) + "%";
      ws.send("set_master", { value: master });
    };
    // Master is a 0..1 level shown as integer percent; precision entry drives it
    // in whole percent to match the readout and the slider's 1% step
    // (40-precision-param-input).
    const masterOut = editorMaster.previousElementSibling;
    if (masterOut?.dataset.precise === "true")
      window.PrecisionField.attach(
        masterOut,
        {
          min: 0,
          max: 100,
          integer: true,
          value: Math.round(master * 100),
          label: "master",
          disabled: false,
        },
        (value) => {
          master = value / 100;
          editorMaster.value = master;
          ws.send("set_master", { value: master });
        },
        (editing) => {
          if (!editing) renderEditor();
        },
      );
  }
}

function editorControlDeclarations(editor = installation.editor || {}) {
  if (Array.isArray(editor.controls))
    return editor.controls.map((item) => ({ ...item, path: item.path || [], identity: paramIdentity(item) }));
  const parameters = (editor.declarations || []).map((item) => ({
    ...item,
    path: item.path || [],
    identity: paramIdentity(item),
  }));
  const events = (editor.events || []).map((item) => ({
    ...item,
    kind: "event",
    path: item.path || [],
    identity: paramIdentity(item),
  }));
  return [...parameters, ...events];
}

// The editor is a one-member ControlSurface. It has no aggregate/mixed state:
// the member is the audition engine itself. Its automation key remains
// `editor` (not selector 0), matching the server-side isolation from Seat 0.
const editorSurface = window.ControlSurface.create({
  getState: () => ({
    ...installation,
    live_controls: { declarations: editorControlDeclarations() },
  }),
  send: ({ name, value }) => {
    const editor = installation.editor;
    if (editor) editor.params[name] = value;
    ws.send("set_editor_param", { name, value });
  },
  sendEvent: ({ identity, elements }) => {
    ws.send("fire_editor_event", { identity, elements });
    return 0;
  },
  sendAutomation: ({ name, args }) => ws.send("set_live_automation", { scope: "editor", id: null, name, args }),
  setInteracting: (editing) => {
    interacting = editing;
  },
  requestRender: () => renderEditor(),
});

function patchRosterRow(name, note, live) {
  return `<button type="button" class="patch-item${
    name === editorPatchChoice ? " selected" : ""
    }" data-patch="${
    esc(name)
    }"><span><strong>${
    esc(name)
    }</strong><small>${
    esc(note || "")
    }</small></span>${
    name === live ? '<span class="patch-live-tag">Live</span>' : ""
    }</button>`;
}

function editorControlsMarkup(declarations, editorMember) {
  return [
    `<div class="editor-master-row"><span>Audition master</span>`,
    `<output data-precise="true">${Math.round(master * 100)}%</output>`,
    `<input id="editor-master" type="range" min="0" max="1" step="0.01" value="${master}"></div>`,
    `<div class="promoted-controls">${
      declarations.length ? editorSurface.tree("editor", null, [editorMember], declarations, false) : '<p class="dim">No manifest controls.</p>'
      }</div>`,
  ].join("");
}
