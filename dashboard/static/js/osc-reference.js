/* The OSC tab: what the dashboard's input port accepts, from `state.osc_input`.

   Parameters and events
   sit together in one address tree, in the manifest's order. An address row
   opens onto its signature, a copyable example and one table row per
   argument. The target picker sits on its own line directly above the list,
   and rewrites every address in it. A leading plane
   letter distinguishes their kinds, without namespace headings. The type spec is in osc-reference.css. */
(function () {
  const $id = (id) => document.getElementById(id);
  const text = (value) => String(value ?? "—").replace(/[&<>"']/g,
    (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[c]);
  const copyButton = (value, label) => `<button type="button" class="btn-quiet osc-copy-button" data-copy-identity="${text(value)}" aria-label="Copy ${text(label)}">`
    + `<span class="copy-label">Copy</span><span class="copy-feedback" role="status"></span></button>`;
  const copy = (label, value) => `<div class="osc-copy"><small>${text(label)}</small><code>${text(value)}</code>${copyButton(value, label)}</div>`;
  const empty = (message) => `<p class="dim">${text(message)}</p>`;
  const num = (value) => (Number.isInteger(value) ? String(value) : String(+Number(value).toPrecision(6)));
  const cell = (value) => (value === undefined || value === null || value === "" ? `<span class="dim">—</span>` : text(typeof value === "number" ? num(value) : value));

  const TARGET_KEY = "bopos.osc.target";
  let target = "all", latest = null;
  try { target = window.localStorage.getItem(TARGET_KEY) || "all"; } catch (_error) { /* storage is optional */ }

  // What the port does with a value outside the declared range (contract
  // §4.3): event fields clamp; parameter arguments pass through untouched.
  function bounds(item, plane) {
    if (item.kind === "text") return "";
    if (plane === "p") return "passed on as sent";
    return item.kind === "float" ? "clamped" : "clamped; a fraction is rejected";
  }
  // A value that would be accepted, for the example line.
  function sample(item) {
    if (item.default !== undefined && item.default !== "") return item.default;
    if (item.kind === "text") return "text";
    if (item.kind === "float") return +(((item.min ?? 0) + (item.max ?? 1)) / 2).toPrecision(3);
    return item.kind === "toggle" ? 1 : item.min ?? 0;
  }
  const kindWord = (item) => (item.kind === "toggle" ? "toggle, 0 or 1" : item.kind);
  function argumentRow(item, index, plane) {
    const ranged = item.kind === "float" || item.kind === "int" || item.kind === "enum";
    const options = item.kind === "enum"
      ? `<small class="osc-arg-note">${item.options.map((label, i) => `${i} ${text(label)}`).join(" · ")}</small>` : "";
    return `<tr><td class="osc-arg-pos">${index}</td><th scope="row">${text(item.name)}${options}</th>`
      + `<td><code>${text(item.tag)}</code> ${text(kindWord(item))}</td>`
      + `<td class="osc-num">${cell(ranged ? item.min : "")}</td><td class="osc-num">${cell(ranged ? item.max : "")}</td>`
      + `<td class="osc-num">${cell(item.default)}</td>`
      + `<td>${item.optional ? "optional" : "required"}</td><td>${cell(bounds(item, plane))}</td></tr>`
      + (plane === "e" && item.description ? `<tr class="osc-arg-desc"><td></td><td colspan="7">${text(item.description)}</td></tr>` : "");
  }
  function argumentTable(items, plane) {
    return `<div class="osc-scroll"><table class="osc-args"><thead><tr><th>#</th><th>Argument</th><th>Type</th>`
      + `<th class="osc-num">Min</th><th class="osc-num">Max</th><th class="osc-num">Default</th><th>Required</th><th>Out of range</th></tr></thead>`
      + `<tbody>${items.map((item, index) => argumentRow(item, index, plane)).join("")}</tbody></table></div>`;
  }
  const exampleLine = (line) => `<div class="osc-example"><code>${text(line)}</code>${copyButton(line, "example")}</div>`;

  // Contract §3.3: what a numeric parameter accepts besides a plain value.
  function automation(address, item) {
    const whole = item.kind !== "float";
    const low = item.min ?? 0, high = item.max ?? 1;
    const mid = whole ? Math.round((low + high) / 2) : +((low + high) / 2).toPrecision(3);
    const forms = [
      ["Fade", "x <duration>", `${num(high)} 2s`, "from where it is now"],
      ["Fade from", "x y <duration>", `${num(low)} ${num(high)} 2s`, "from x to y"],
      ["Segments", "a <duration> b <duration> …", `${num(high)} 500ms ${num(mid)} 2s`, "one after another, from where it is now"],
      ["Loop", "loop a <duration> b <duration> …", `loop ${num(high)} 1s ${num(low)} 1s`, "the segments, forever"],
      ["LFO", "lfo <shape> <min> <max> <period> [p:<0..1>] [f] [c:<n>]", `lfo sine ${num(low)} ${num(high)} 4s`, "sine tri saw square sh drift"],
      ["Stop", "stop", "stop", "holds the value it has reached"],
    ];
    return `<h4 class="label-section">Fades, loops and LFOs</h4><div class="osc-scroll"><table class="osc-args osc-forms"><tbody>${forms.map(([name, signature, args, note]) =>
      `<tr><th scope="row">${name}</th><td><code>${text(signature)}</code><small class="osc-arg-note">${text(note)}</small></td>`
      + `<td class="osc-form-example"><code>${text(`${address} ${args}`)}</code>${copyButton(`${address} ${args}`, `${name} example`)}</td></tr>`).join("")}</tbody></table></div>`
      + `<p class="dim osc-note">A duration is a number of milliseconds, or text such as <code>250ms</code>, <code>10s</code>, <code>1.5m</code>, <code>2h</code>. `
      + `Each message replaces the one before it${whole ? "; this parameter steps through whole numbers" : ""}. Curve <code>c:&lt;n&gt;</code> may end any fade.</p>`;
  }

  // An address reads parent path dimmed, own name in the name weight.
  const addressHtml = (address, name) => `<span class="osc-address"><span class="osc-address-parent">${text(address.slice(0, address.length - name.length))}</span>`
    + `<span class="osc-address-name">${text(name)}</span></span>`;
  function addressFold(plane, item) {
    const short = `/${target}/${item.identity}`, explicit = `/${target}/${plane}/${item.identity}`;
    const address = item.short_ok ? short : explicit;
    const args = plane === "e" ? item.fields : [{...item, name: "value", optional: false}];
    const tags = args.length ? args.map((a) => (a.optional ? `[${a.tag}]` : a.tag)).join(" ") : "no arguments";
    const example = [address, ...args.map(sample)].join(" ");
    const other = item.short_ok
      ? `<p class="dim osc-note">Explicit form <code>${text(explicit)}</code></p>`
      : `<p class="osc-flag">⚠ <code>${text(short)}</code> is ambiguous, so this address needs its <code>/${plane}/</code>.</p>`;
    const body = (item.description ? `<p class="osc-description">${text(item.description)}</p>` : "")
      + `<p class="osc-signature">${addressHtml(address, item.name)}<span class="osc-signature-args"> ${text(args.map((a) => (a.optional ? `[${a.name}]` : a.name)).join(" "))}</span></p>`
      + exampleLine(example)
      + (args.length ? argumentTable(args, plane) : `<p class="dim osc-note">Takes no arguments.</p>`)
      + (plane === "p" && item.kind !== "text" ? automation(address, item) : "")
      + other;
    // Parameter or event: the plane letter leads, the kind follows as a plain word.
    const kind = plane === "e" ? "event" : item.kind;
    const mark = `<span class="osc-plane osc-plane-${plane}" ${Tip.attrs(plane === "e"
      ? "Event: fires once. Its explicit address has /e/." : "Parameter: holds a value. Its explicit address has /p/.")}>${plane}</span>`;
    const id = `osc.address.${plane}.${item.identity}`;
    return `<details class="fold osc-entry" data-fold="${text(id)}" data-osc-plane="${plane}"${Fold.isOpen(id, {open: false}) ? " open" : ""}>`
      + `<summary class="fold-head">${mark}${item.short_ok ? "" : `<span class="fold-warn" role="img" aria-label="warning">⚠</span>`}`
      + `${addressHtml(address, item.name)}<span class="osc-tags">${text(tags)}</span>`
      + `<span class="osc-kind-word">${text(kind)}</span></summary>`
      + `<div class="fold-body">${body}</div></details>`;
  }

  // The same tree as the manifest editor and the Control cards: a node's own
  // addresses, then its sub-nodes, each in the order the manifest gives.
  function addressTree(ref) {
    const find = {e: new Map(ref.events.map((e) => [e.identity, e])), p: new Map(ref.params.map((p) => [p.identity, p]))};
    const root = {path: [], leaves: [], nodes: new Map()};
    for (const [plane, identity] of ref.order || []) {
      const item = find[plane].get(identity);
      if (!item) continue;
      let node = root;
      for (const segment of item.path || []) {
        if (!node.nodes.has(segment)) node.nodes.set(segment, {path: [...node.path, segment], leaves: [], nodes: new Map()});
        node = node.nodes.get(segment);
      }
      node.leaves.push(addressFold(plane, item));
    }
    const draw = (node) => {
      return `<div class="osc-node" style="--depth:${node.path.length}">${node.leaves.join("")}${[...node.nodes.values()].map(draw).join("")}</div>`;
    };
    return draw(root);
  }

  function targetPicker(ref, seats) {
    const options = [["all", "all"],
      // A group is addressed by its name by default (Bob, 2026-11-29); §4.3 accepts g<id> too.
      ...ref.groups.map((g) => [g.name || `g${g.id}`, `group ${g.name ? `${g.name} · g${g.id}` : `g${g.id}`}`]),
      ...seats.map((s) => [String(s.id), `Seat ${s.id}${s.name ? ` · ${s.name}` : ""}`])];
    if (!options.some(([value]) => value === target)) target = "all";
    return `<label class="osc-target-pick"><span>Target</span><select id="osc-target-select">${options.map(([value, label]) =>
      `<option value="${text(value)}"${value === target ? " selected" : ""}>${text(label)}</option>`).join("")}</select></label>`;
  }

  // The OSCQuery tree of this input, served on TCP (contract §4.3): the URL an
  // OSCQuery client is given, or why there isn't one.
  function queryLine(input) {
    if (!input.oscquery_port) return `<p class="dim osc-query-note">The OSCQuery description is not running; the notice above says why.</p>`;
    if (!input.host) return "";
    const host = input.host.includes(":") ? `[${input.host}]` : input.host;
    return copy("OSCQuery", `http://${host}:${input.oscquery_port}/`);
  }

  function render(data) {
    const input = data && data.osc_input;
    if (!input || !input.reference) return;
    latest = data;
    const ref = input.reference, active = input.target || {};
    const mode = {off: "Live", simulate: "Simulation", edit: "Patch Edit"}[active.mode] || active.mode;
    $id("osc-target").textContent = active.patch
      ? `Generated from ${active.mode === "edit" ? "the edited patch" : "the fleet patch"} ${active.patch} · ${mode}`
      : `No patch is active in ${mode}; only commands and groups apply.`;
    const seats = Object.values(data.seats || {}).filter((s) => s && s.id != null).sort((a, b) => a.id - b.id);
    // A select the operator has open must not be rebuilt under them.
    $id("osc-endpoint").innerHTML = (input.host ? copy("IP", input.host) : `<p class="dim">The dashboard could not find its LAN address.</p>`)
      + copy("Port", input.port) + queryLine(input);
    if (document.activeElement?.id !== "osc-target-select") {
      $id("osc-target-line").innerHTML = targetPicker(ref, seats);
      $id("osc-target-select").onchange = (event) => {
        target = event.target.value;
        try { window.localStorage.setItem(TARGET_KEY, target); } catch (_error) { /* storage is optional */ }
        event.target.blur();
        render(latest);
      };
    }
    $id("osc-commands").innerHTML = `<div class="osc-rows">${ref.commands.map((c) =>
      `<div class="osc-row"><code>${text(c.address)} ${text(c.args)}</code>`
      + `<div class="osc-detail">${text(c.note)}</div></div>`).join("")}</div>`;
    // /point is the canonical address (contract §4.3); /pt is accepted as its short form,
    // and devices always receive /pt.
    $id("osc-points").innerHTML = `<div class="osc-rows">${(ref.points || []).map((c) =>
      `<div class="osc-row"><code>${text(c.address)} ${text(c.args)}</code>`
      + `<div class="osc-detail">${text(c.note)}</div></div>`).join("")}</div>`
      + `<p class="dim osc-note">x, y and r in metres from the room's origin; f is the falloff, 0 linear, 1 smooth, 2 gauss; ids count from 0. `
      + `Send moving points at 20–30 Hz; silence holds. <code>/pt</code> works too; devices always receive <code>/pt</code>.</p>`;
    $id("osc-addresses").innerHTML = (ref.order || []).length ? addressTree(ref)
      : empty("This patch declares no parameters or events.");
    // All, Seats and groups on separate lines. A group lists its name first,
    // the default way to address it, then its g<id>, which the port accepts as
    // well and which survives a rename.
    $id("osc-groups").innerHTML = `<dl class="osc-targets"><dt>All</dt><dd><span class="osc-target">/all/</span></dd>`
      + `<dt>Seats</dt><dd><span class="osc-target">/&lt;seat number&gt;/</span>${seats.length ? `<span class="osc-target-seats">${seats.map((s) => `<span class="osc-target-alt">/${s.id}/</span>`).join("")}</span>` : ""}</dd>`
      + `<dt>Groups</dt><dd>${ref.groups.length ? `<div class="osc-target-groups"><small>by name</small><small>by id</small>${ref.groups.map((g) =>
        `<span class="${g.name ? "osc-target" : "osc-target-alt"}">${g.name ? `/${text(g.name)}/` : "(unnamed)"}</span><span class="${g.name ? "osc-target-alt" : "osc-target"}">/g${g.id}/</span>`).join("")}</div>`
        : `<span class="dim">No groups.</span>`}</dd></dl>`;
    $id("osc-recent").innerHTML = input.recent.length
      ? [...input.recent].reverse().map((r) => `<div class="osc-recent-row osc-recent-${text(r.kind)}">`
        + `<time>${new Date(r.time * 1000).toLocaleTimeString([], {hour12: false})}</time><span class="osc-who">${text(r.sender)}</span>`
        + `<code>${text(r.address || "—")}</code><span class="osc-why">${text(r.reason)}</span></div>`).join("")
      : empty("Nothing rejected or clamped.");
  }
  ws.on("state", render);
})();
