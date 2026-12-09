// Shared target-card renderer. Desktop Control mounts one instance per
// authored selector with a single-select picker; Remote mounts one derived
// instance that emits All, every group and every Seat without picker chrome.
// The host owns fleet state, transport and page furniture. This component owns
// card markup, ControlSurface state, Remote command state.
(function () {
  "use strict";

  const esc = value => String(value ?? "—").replace(
    /[&<>"']/g,
    character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[character]),
  );
  const destructiveCommands = new Set(["updatebopos", "reboot", "shutdown"]);
  const CARD_MAX_WIDTH = 560;
  const CARD_GAP = 12;

  function create({
    host,
    id = "control",
    storageKey = "bopos.target.control",
    capabilities = {},
    // Control owns card membership persistence, so its picker has no key.
    initialTarget = null,
    defaultOpen = true,
    singleTarget = false,
    unavailableTargets = () => new Set(),
    onTargetChange,
    onOpenChange,
    onRemove,
    getState,
    isInteracting,
    setInteracting,
    send,
    sendEvent,
    sendAutomation,
    replay,
    sendCommand,
    // The desktop can hand off device lifecycle to its Devices tab; Remote
    // instead enables the per-card commands because it has no such tab.
    openDevice,
    identify,
  }) {
    if (!host) throw new Error("ControlColumn requires a host");
    host.classList.add("control-column");
    const fullManifest = capabilities.fullManifest ?? false;
    const showTargetPicker = capabilities.targetPicker ?? true;
    const deriveAllTargets = capabilities.deriveAllTargets ?? false;
    const showDeviceCommands = capabilities.deviceCommands ?? false;
    const showDeviceHandoff = capabilities.deviceHandoff ?? false;
    // Remote: a Seat card names its device, and its status dot identifies it
    // (83-identify-from-status-dot). Control keeps the plain card.
    const identifyDevices = capabilities.identifyDevices ?? false;
    const identifySentAt = new Map();
    const IDENTIFY_PULSE_MS = 1200;
    const groupSlot = capabilities.groupSlot || (() => -1);
    host.classList.add("target-card");
    if (deriveAllTargets) host.classList.add("control-column-derived");
    // The shell is the labelled region. Its name is refreshed with its target.
    host.setAttribute("role", "region");
    // Control's picker and close action precede its controls in DOM order.
    host.innerHTML = `${showTargetPicker ? `<div class="control-column-head"><div class="control-column-picker"></div>${onRemove
        ? '<button type="button" class="control-column-close" title="Remove card" aria-label="Remove card">✕</button>' : ""}</div>` : ""}
      <div class="control-column-cards"><p class="empty">Waiting for devices…</p></div>
      <output class="control-column-status" role="status" aria-live="polite"></output>`;
    const cards = host.querySelector(".control-column-cards");
    const pickerHost = host.querySelector(".control-column-picker");
    const status = host.querySelector(".control-column-status");
    const closeButton = host.querySelector(".control-column-close");
    // Momentary, not latching: no `aria-pressed`, or design-language §8 gives
    // it the latching square radius (and announces a state it does not have).
    if (closeButton) closeButton.onclick = () => onRemove();

    const openCommandTargets = new Set();
    const openOverflows = new Set();
    let pendingHold = null;
    // A heartbeat render during a hold waits for the hold to end, so the
    // held button is never replaced under the operator's finger.
    let renderAfterHold = false;

    function cancelHold() {
      if (!pendingHold) return;
      clearTimeout(pendingHold.timer);
      pendingHold.button.classList.remove("holding");
      pendingHold = null;
      document.removeEventListener("pointerup", cancelHold, true);
      document.removeEventListener("pointercancel", cancelHold, true);
      document.removeEventListener("visibilitychange", cancelHiddenHold);
      window.removeEventListener("blur", cancelHold);
      if (renderAfterHold) {
        renderAfterHold = false;
        renderCards();
      }
    }

    function cancelHiddenHold() {
      if (document.hidden) cancelHold();
    }

    const state = () => getState?.() || {devices: {}, seats: {}, groups: {}};

    function seats() {
      return Object.values(state().seats || {})
        .sort((a, b) => Number(a.id) - Number(b.id));
    }

    function groups() {
      return Object.values(state().groups || {})
        .sort((a, b) => Number(a.id) - Number(b.id));
    }

    function groupSeats(groupId) {
      return seats().filter(seat =>
        (seat.groups || []).map(Number).includes(Number(groupId)));
    }

    function deviceForSeat(seat) {
      if (!seat) return null;
      const installation = state();
      const devices = Object.values(installation.devices || {});
      return (seat.bound ? installation.devices?.[seat.bound] : null) ||
        devices.find(device =>
          device.virtual && Number(device.seat_id) === Number(seat.id));
    }

    const surface = window.ControlSurface.create({
      getState: state,
      deviceForSeat,
      send: ({scope, id: targetId, name, value}) => {
        const numericId = targetId == null ? null : Number(targetId);
        send?.({scope, id: numericId, name, value});
        updateLocalParams(scope, numericId, name, value);
      },
      sendEvent,
      sendAutomation,
      setInteracting,
      // One live region per authored Control card, or one for derived Remote.
      announce: message => { status.value = `${terseTarget()}: ${message}`; },
      requestRender: () => render(),
    });

    function targetSpec() {
      const unavailable = unavailableTargets?.() || new Set();
      const sections = window.TargetPicker.seatSections({
        groups: groups(),
        seats: seats(),
        groupSelector: "id",
      }).map(section => ({
        ...section,
        chips: (section.chips || []).map(chip => ({
          ...chip,
          disabled: chip.disabled || unavailable.has(chip.value),
        })),
      }));
      return {
        label: "Control target",
        sections,
        multiple: !singleTarget,
        allDisabled: unavailable.has("all"),
      };
    }

    // The closed Control picker is the card title; Remote uses a document label.
    function terseTarget() {
      if (deriveAllTargets) return "Remote";
      return window.TargetPicker.terse(
        targetPicker.selection(), targetSpec().sections, {emptyTerse: "no target"});
    }

    const targetPicker = showTargetPicker
      ? window.TargetPicker.create({
          host: pickerHost,
          id,
          storageKey,
          initialSelection: initialTarget,
          defaultOpen,
          onOpenChange,
          pruneFallback: "empty",
          spec: targetSpec,
          onChange: selection => {
            renderCards();
            nameRegion();
            onTargetChange?.(selection);
          },
        })
      : {
          selection: () => [
            "all",
            ...groups().map(group => `g${group.id}`),
            ...seats().map(seat => String(seat.id)),
          ],
          dropped: () => [],
          render: () => {},
          reveal: () => {},
          set: () => {},
        };

    function nameRegion() {
      host.setAttribute("aria-label", deriveAllTargets
        ? "Remote controls"
        : `Control card ${terseTarget()}`);
    }

    function identityClasses(scope, targetId) {
      if (scope === "all") return " target-card target-card-all";
      if (scope !== "group") return " target-card";
      const slot = Number(groupSlot(targetId));
      return slot >= 0 && slot < window.GroupSlots.palette.length
        ? ` target-card target-card-group group-slot-${slot + 1}`
        : " target-card";
    }

    function identityStyle(scope, targetId) {
      if (scope !== "group") return "";
      const slot = Number(groupSlot(targetId));
      return slot >= 0 && slot < window.GroupSlots.palette.length
        ? ` style="--group-colour:var(--group-slot-${slot + 1})"`
        : "";
    }

    function decorateHost() {
      host.classList.remove(
        "target-card-all", "target-card-group",
        "group-slot-1", "group-slot-2", "group-slot-3", "group-slot-4",
      );
      host.style.removeProperty("--group-colour");
      if (deriveAllTargets) return;
      const selector = targetPicker.selection()[0];
      if (selector === "all") host.classList.add("target-card-all");
      if (!/^g\d+$/.test(selector || "")) return;
      const slot = Number(groupSlot(Number(selector.slice(1))));
      if (slot < 0 || slot >= window.GroupSlots.palette.length) return;
      host.classList.add("target-card-group", `group-slot-${slot + 1}`);
      host.style.setProperty("--group-colour", `var(--group-slot-${slot + 1})`);
    }

    function liveSchema() {
      const schema = state().live_controls;
      if (!schema || typeof schema.patch !== "string" ||
          !Array.isArray(schema.declarations)) return null;
      // `controls` is the manifest's one order, params and events together.
      const items = Array.isArray(schema.controls) ? schema.controls : [
        ...schema.declarations,
        ...(Array.isArray(schema.events) ? schema.events : []),
      ];
      const visible = fullManifest
        ? items
        : items.filter(declaration => declaration?.dashboard === true);
      const valid = visible.every(declaration =>
        declaration &&
        typeof declaration.identity === "string" &&
        declaration.identity.length > 0 &&
        typeof declaration.name === "string" &&
        (declaration.path == null || Array.isArray(declaration.path)));
      if (!valid) return null;
      return {
        patch: schema.patch,
        declarations: visible.map(declaration => ({
          ...declaration,
          path: declaration.path || [],
        })),
      };
    }

    function liveEventSchema() {
      const schema = state().live_controls;
      if (!schema || typeof schema.patch !== "string" ||
          !Array.isArray(schema.events)) return null;
      return {
        patch: schema.patch,
        events: schema.events.filter(declaration =>
          declaration &&
          typeof declaration.identity === "string" &&
          declaration.identity.length > 0 &&
          (fullManifest || declaration.dashboard === true)),
      };
    }

    function replayButton(scope, targetId, disabled) {
      return `<button class="send-all" data-replay-live data-live-scope="${scope}"${targetId == null ? "" : ` data-live-id="${esc(targetId)}"`} ${disabled ? "disabled" : ""}>Send all</button>`;
    }

    // D8's overflow. `Send all` is a rescue action for a returning node, not a
    // live gesture, and on a desktop host the device hand-off keeps it company —
    // so one ⋯ per card replaces both a permanent button and, on Control, a
    // whole `Device setup` disclosure. A group card has neither and renders no
    // ⋯ at all rather than an empty menu.
    function cardOverflow(scope, targetId, device, schemaAvailable) {
      const items = [];
      if (scope === "all" || scope === "seat") {
        items.push(replayButton(scope, targetId, !schemaAvailable));
      }
      if (showDeviceHandoff && scope === "seat" && device && openDevice) {
        items.push(`<button type="button" class="open-device" data-open-device="${esc(device.uid)}">Device setup…</button>`);
      }
      if (!items.length) return "";
      const key = `${scope}:${targetId ?? "all"}`;
      // `icon-menu` is the app-wide opt-out from design-language §9's ▸/▾
      // (`style.css` §9): this summary IS the icon, and a marker beside the ⋯
      // reads as two controls.
      return `<details class="live-card-overflow icon-menu" data-overflow-key="${esc(key)}"${
        openOverflows.has(key) ? " open" : ""}>
        <summary title="More actions" aria-label="More actions">⋯</summary>
        <div class="live-card-overflow-menu">${items.join("")}</div>
      </details>`;
    }

    function commandLabel(command) {
      return command === "updatebopos"
        ? "Update bopOS"
        : command.replaceAll("-", " ").replaceAll("_", " ");
    }

    // Remote only, since D8. Framework verbs are selector-targeted just like
    // the card's params and events: All, group and Seat each keep their own
    // command disclosure. Desktop Control still hands exact-device lifecycle
    // work to the Devices tab.
    function targetCommands(scope, targetId) {
      if (!showDeviceCommands) return "";
      const key = `${scope}:${targetId ?? "all"}`;
      const commands = (state().facilitator_commands || []).map(command =>
        `<button data-target-command="${esc(command)}" data-live-scope="${esc(scope)}"${targetId == null ? "" : ` data-live-id="${esc(targetId)}"`} class="${destructiveCommands.has(command) ? "hold" : ""}">${esc(commandLabel(command))}${destructiveCommands.has(command) ? " — hold" : ""}</button>`).join("");
      if (!commands) return "";
      return `<details class="device-commands" data-command-key="${esc(key)}" ${openCommandTargets.has(key) ? "open" : ""}><summary>Device commands</summary><div>${commands}</div></details>`;
    }

    function seatDot(device, live, deviceName) {
      if (!identifyDevices || !identify || !device || device.virtual) {
        return `<i class="dot ${live ? "ok" : ""}" aria-hidden="true"></i>`;
      }
      // Timed from the click, so a heartbeat re-render mid-pulse keeps it.
      const elapsed = performance.now() - (identifySentAt.get(device.uid) ?? -Infinity);
      const pulsing = elapsed < IDENTIFY_PULSE_MS;
      const dot = `<i class="dot ${live ? "ok" : ""}${pulsing ? " identify-pulse" : ""}"${
        pulsing ? ` style="animation-delay:-${Math.round(elapsed)}ms"` : ""} aria-hidden="true"></i>`;
      return `<button type="button" class="dot-identify" data-identify-uid="${esc(device.uid)}" title="Identify ${esc(deviceName)}" aria-label="Identify ${esc(deviceName)}">${dot}</button>`;
    }

    function liveCard(scope, item, members, declarations, schemaAvailable, patch) {
      const targetId = scope === "all" ? null : Number(item.id);
      const empty = members.length === 0;
      const device = scope === "seat" ? deviceForSeat(item) : null;
      const live = !!device?.online && Number(device.engine_alive) !== 0;
      const name = scope === "all"
        ? "All Seats"
        : (item.name || `${scope === "group" ? "Group" : "Seat"} ${item.id}`);
      const deviceName = identifyDevices && device && window.DeviceIdentity
        ? window.DeviceIdentity.primary(device, state()) : "";
      const meta = scope === "all"
        ? `${members.length} Seats`
        : scope === "group"
          ? `g${item.id} · ${members.length} ${members.length === 1 ? "Seat" : "Seats"}`
          : `Seat ${item.id} · ${deviceName ? `${deviceName} · ` : ""}${device ? (device.online ? "online" : "offline") : (item.bound ? "offline" : "unbound")}`;
      // A Seat with no live device gets no fire buttons, the gate Device detail
      // already applies (`!seat || !live`). `device` is whatever stands behind
      // the Seat in the current mode: its bound node in Live, or its virtual
      // audition device in Simulation, where an unbound Seat has one too.
      const eventGate = scope === "seat" && !live
        ? {disabled: true, reason: device?.online
          ? "Audio engine stopped — events can't be fired until it runs again."
          : device || item.bound
            ? "Offline — events can't be fired until this Seat's device is back."
            : "Unbound Seat — bind a device to it before firing events."}
        : {};
      const controls = declarations.length
        ? `<div class="promoted-controls">${surface.tree(scope, targetId, members, declarations, empty, eventGate)}</div>`
        : "";
      const cardKey = `${scope}:${targetId ?? "all"}`;
      // An emptied group keeps its column and says so out loud: `aria-disabled`
      // rather than a member count in a `<small>` nobody reads aloud (D5).
      const emptyGroup = scope === "group" && empty;
      const identity = deriveAllTargets ? identityClasses(scope, targetId) : "";
      const identityCss = deriveAllTargets ? identityStyle(scope, targetId) : "";
      return `<article class="live-card ${scope}-card${identity}${emptyGroup ? " empty-group" : ""}${scope === "seat" && !live ? " offline" : ""}"${identityCss} data-live-scope="${scope}"${targetId == null ? "" : ` data-live-id="${targetId}"`}${emptyGroup ? ' aria-disabled="true"' : ""}>
        <div class="live-card-head">${scope === "seat" ? seatDot(device, live, deviceName) : ""}<span class="name"><strong>${esc(name)}</strong><small>${esc(meta)}</small></span>${cardOverflow(scope, targetId, device, schemaAvailable)}</div>
        ${controls}${targetCommands(scope, targetId)}
      </article>`;
    }

    function selectedCard(selector, declarations, available, patch) {
      if (selector.startsWith("g") || selector.startsWith("group:")) {
        const catalog = groups();
        const group = selector.startsWith("g")
          ? catalog.find(item => `g${item.id}` === selector)
          : catalog.find(item => item.name === selector.slice(6));
        return group
          ? liveCard("group", group, groupSeats(group.id), declarations, available, patch)
          : null;
      }
      const seat = seats().find(item => String(item.id) === selector);
      return seat
        ? liveCard("seat", seat, [seat], declarations, available, patch)
        : null;
    }

    function selectionMode(selection) {
      if (!selection.length) return "none";
      if (selection.includes("all")) return "all";
      const kinds = new Set(selection.map(entry =>
        entry.startsWith("g") || entry.startsWith("group:") ? "groups" : "seats"));
      return kinds.size === 1 ? [...kinds][0] : "mixed";
    }

    function lostLabel(selector) {
      if (selector.startsWith("group:")) return `Group ${selector.slice(6)}`;
      if (/^g\d+$/.test(selector)) return `Group ${selector.slice(1)}`;
      return `Seat ${selector}`;
    }

    function unresolvedTarget() {
      const lost = targetPicker.dropped();
      const said = lost.length
        ? `${lost.map(lostLabel).join(", ")} ${lost.length === 1 ? "is" : "are"} no longer in this venue.`
        : "No target chosen.";
      return `<p class="live-unresolved">${esc(said)}<button type="button" data-choose-target>choose a target</button></p>`;
    }

    // Keyboard focus survives a repaint through the surface's `repaint`, which
    // Patch Edit uses too.
    const repaint = (markup, bind) => surface.repaint(cards, markup, bind);

    function renderCards() {
      if (isInteracting?.()) return;
      if (pendingHold) {
        renderAfterHold = true;
        return;
      }
      const schema = liveSchema();
      const declarations = schema?.declarations || [];
      const allSeats = seats();
      const available = declarations.length > 0;
      const selection = targetPicker.selection();
      const patch = schema?.patch;
      cards.dataset.liveView = selectionMode(selection);
      if (!selection.length) {
        cards.style.removeProperty("--target-grid-max");
        repaint(unresolvedTarget(), () => {
          cards.querySelector("[data-choose-target]").onclick = () =>
            targetPicker.reveal();
        });
        return;
      }
      const rendered = deriveAllTargets
        ? [
            liveCard(
              "all", {}, allSeats, declarations,
              available && allSeats.length > 0, patch,
            ),
            ...selection.filter(entry => entry !== "all")
              .map(entry => selectedCard(entry, declarations, available, patch))
              .filter(Boolean),
          ]
        : selection.includes("all")
        ? [liveCard(
            "all", {}, allSeats, declarations,
            available && allSeats.length > 0, patch,
          )]
        : selection
            .map(entry => selectedCard(entry, declarations, available, patch))
            .filter(Boolean);
      if (deriveAllTargets && rendered.length) {
        cards.style.setProperty(
          "--target-grid-max",
          `${rendered.length * CARD_MAX_WIDTH + (rendered.length - 1) * CARD_GAP}px`,
        );
      } else {
        cards.style.removeProperty("--target-grid-max");
      }
      repaint(rendered.join("") || '<p class="empty">No Seats</p>', bindCards);
    }

    function updateLocalParams(scope, targetId, identity, value) {
      const members = scope === "all"
        ? seats()
        : scope === "group"
          ? groupSeats(targetId)
          : seats().filter(seat => Number(seat.id) === Number(targetId));
      for (const seat of members) {
        seat.params ||= {};
        seat.params[identity] = value;
      }
    }

    function bindCards() {
      surface.bind(cards);
      cards.querySelectorAll("[data-replay-live]").forEach(button => {
        button.onclick = () => replay?.({
          scope: button.dataset.liveScope,
          ...(button.dataset.liveId == null
            ? {}
            : {id: Number(button.dataset.liveId)}),
        });
      });
      cards.querySelectorAll("details[data-overflow-key]").forEach(details => {
        details.ontoggle = () => {
          if (details.open) openOverflows.add(details.dataset.overflowKey);
          else openOverflows.delete(details.dataset.overflowKey);
        };
      });
      cards.querySelectorAll("[data-identify-uid]").forEach(button => {
        button.onclick = () => {
          identifySentAt.set(button.dataset.identifyUid, performance.now());
          identify?.(button.dataset.identifyUid);
          render();
        };
      });
      cards.querySelectorAll("[data-open-device]").forEach(button => {
        button.onclick = () => openDevice?.(button.dataset.openDevice);
      });
      cards.querySelectorAll("[data-target-command]").forEach(button =>
        bindCommandButton(button));
      cards.querySelectorAll("details[data-command-key]").forEach(details => {
        details.ontoggle = () => {
          if (details.open) openCommandTargets.add(details.dataset.commandKey);
          else openCommandTargets.delete(details.dataset.commandKey);
        };
      });
    }

    function bindCommandButton(button) {
      const command = button.dataset.targetCommand;
      const card = button.closest(".live-card");
      const target = card?.querySelector(".name strong")?.textContent || "target";
      const payload = {
        scope: button.dataset.liveScope,
        ...(button.dataset.liveId == null ? {} : {id: Number(button.dataset.liveId)}),
        verb: command,
      };
      if (!destructiveCommands.has(command)) {
        button.onclick = () => {
          if (window.confirm(`${commandLabel(command)} ${target}?`)) {
            sendCommand?.(payload);
          }
        };
        return;
      }
      button.onpointerdown = event => {
        if (event.button !== 0) return;
        cancelHold();
        button.classList.add("holding");
        pendingHold = {button, timer: setTimeout(() => {
          sendCommand?.(payload);
          cancelHold();
        }, 1200)};
        document.addEventListener("pointerup", cancelHold, true);
        document.addEventListener("pointercancel", cancelHold, true);
        document.addEventListener("visibilitychange", cancelHiddenHold);
        window.addEventListener("blur", cancelHold);
      };
      button.onpointerup = cancelHold;
      button.onpointercancel = cancelHold;
      button.onpointerleave = cancelHold;
    }

    function render() {
      targetPicker.render();
      nameRegion();
      decorateHost();
      renderCards();
    }

    function refresh(nextState) {
      surface.refreshAnchors(nextState);
      render();
    }

    function reportEventScheduled(data) {
      const declaration = (liveEventSchema()?.events || [])
        .find(item => item.identity === data.identity);
      status.value = `${declaration?.name || data.identity} scheduled · ${data.lead_ms} ms`;
    }

    return {
      render,
      refresh,
      reportEventScheduled,
      target: () => targetPicker.selection(),
      setTarget: next => targetPicker.set(next),
      revealTarget: () => targetPicker.reveal(),
      focus: () => {
        host.scrollIntoView({block: "nearest", inline: "nearest"});
        pickerHost?.querySelector("summary")?.focus();
      },
      setSole: () => {},
      destroy: () => {
        renderAfterHold = false;
        cancelHold();
        targetPicker.destroy?.();
        host.remove();
      },
      element: host,
    };
  }

  window.ControlColumn = {create};
})();
