// SVG top-down floor plan and spatial point authoring. Coordinates are metres,
// origin top-left, x right, y down. Coloured fields show authored falloff
// geometry; the browser never sends per-device gains (nodes own decomposition).
(function () {
  const NS = "http://www.w3.org/2000/svg";
  // Markers, numerals, rings, hit areas, handles and the origin mark are drawn in
  // screen pixels inside a `.seat-map-px` group scaled by metres-per-pixel, so they
  // keep one size at any room size (seats-map-large/2-screen-markers). Whatever
  // carries a position keeps a plain translate(x y) on itself and takes the scale on
  // that inner group: updateDisplay and applyObserved rewrite those translates.
  // A press becomes a drag after this many screen pixels, not metres.
  const MOVE_SLOP = {mouse: 5, touch: 10, pen: 5};
  const DRAG_REACH = 3;   // px past a marker's drawn edge that still grabs it for a drag
  const HIT_REACH = 12, HIT_MIN = 13;   // px past a marker's edge that still counts as a hit
  const SELECTED_RING = 3, HALO_GAP = 9;
  const RAIL_GAP = 5, RAIL_STEP = 5;
  const NUMBER_PX = {small: 11, big: 13};
  const DEFAULT_NAME = /^seat\s*\d+$/i;
  // Unplaced Seats are chips in the HTML strip under the map, not nodes in the
  // drawing, so the viewBox holds only the room (seats-map-large/1-tray-strip).
  // The strip's drop test runs in screen space, which keeps working once the
  // map has a camera.
  const CHIP_SLOP = {mouse: 5, touch: 10, pen: 5};
  const TRAY_EMPTY = "Every Seat is placed. Drag one here to unplace it.";

  // Optional device-name labels on Seats (81-seats-tab/2-seat-device-names).
  // A per-viewer convenience, off by default so the map reads as before.
  const DEVICE_NAMES = "bopos.seat-device-names";
  const LABEL_MAX = 16;
  let deviceNames = (() => {
    try { return localStorage.getItem(DEVICE_NAMES) === "1"; }
    catch (_error) { return false; }
  })();
  function setDeviceNames(value) {
    deviceNames = !!value;
    try { localStorage.setItem(DEVICE_NAMES, deviceNames ? "1" : "0"); }
    catch (_error) { /* private mode: the choice just doesn't persist */ }
  }
  function deviceName(device, installation) {
    return device && window.DeviceIdentity ? DeviceIdentity.primary(device, installation) : "";
  }

  const LISTENER_RANGE_MIN = 0.5; // audition-falloff/2-range-widget floor
  const LISTENER_RANGE_DEFAULT = 3.0; // matches state.py LISTENER_RANGE_DEFAULT
  // 22-listener-range-ux: heading and range are disjoint gestures. The tip is a
  // pure aim handle at a fixed distance; range is scrubbed on a fixed collar that
  // never leaves the dot, so range stays settable with the listener at any edge.
  // Bob, 2026-12-08 (question 2): the handle and collar are screen-sized, which is
  // what the old 0.9 m and 0.45 m drew in the default 10 x 8 m room.
  const LISTENER_HANDLE = 60;    // px
  const LISTENER_COLLAR = 30;    // px, fixed — never grows with range
  const LISTENER_SCRUB_GAIN = 2.5;      // ratified: relative pointer-distance delta
  const LISTENER_SCRUB_FINE = 0.25;     // shift multiplier
  const ELEMENT_COLOURS = ["#45d483", "#5ea7ff", "#f2b84b", "#db79ff", "#ff7380", "#55d9d2"];
  const POINT_COLOURS = ["#5ea7ff", "#f2b84b", "#db79ff", "#ff7380", "#55d9d2", "#45d483"];
  let seatDrag = null, pointDrag = null, listenerDrag = null, headingDrag = null, rangeDrag = null, chipDrag = null;
  let last = null;
  let panDrag = null, pinchDrag = null, cameraFrame = 0, edgeFrame = 0;
  const pointers = new Map();
  // The camera: where the map's box looks into the room. `fitted` follows room
  // and box changes; a moved camera survives heartbeat renders and resizes.
  // `scene` is what the last render drew, so a camera change can re-lay it out
  // without rebuilding anything.
  const camera = {scale: 1, offset: [0, 0], fitted: true};
  const scene = {W: 10, D: 8, gap: 2, wide: false, seats: [], box: [1, 1]};
  // Stable Seat roots are also used by the list/map linking behaviour.
  const seatNodes = new Map();
  let map = null, focusedSeat = null, hoveredSeat = null;
  let pulsingSeat = null, pulseUntil = 0, pulseTimer = 0;
  const signatures = {};
  const changed = (key, value) => {
    const signature = JSON.stringify(value);
    if (signatures[key] === signature) return false;
    signatures[key] = signature;
    return true;
  };
  let selectedPoint = null;
  let lastClick = {seatId: null, time: 0};
  let pointFrame = {};
  // What the fleet was last sent and who sent it: the server's `observed_points`
  // snapshot (points, driver, since, live, can_take_over). Null until it arrives.
  let observed = null;
  let pendingObserved = null, observedFrame = 0;
  let lastPointSend = 0;
  let lastListenerSend = 0;
  let valueLabelTimer = null;
  // Survives the re-render a gesture provokes: the keyboard/wheel paths send
  // set_listener, the server broadcasts, and render() rebuilds the puck — which
  // would otherwise wipe the label a few frames after it appeared.
  let valueLabelGesture = null;
  let valueLabelUntil = 0;
  let editorLast = null;
  let editorPointDrag = null;
  let selectedEditorPoint = null;
  let lastEditorPointSend = 0;
  const drafts = new Map();

  function el(name, attrs, parent) {
    const node = document.createElementNS(NS, name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (parent) parent.appendChild(node);
    return node;
  }
  const status = d => d.online ? (Number(d.engine_alive) === 0 ? "crashed" : "online") : "offline";
  const round = value => Math.round(Number(value) * 100) / 100;
  const clone = value => JSON.parse(JSON.stringify(value));
  // `Number(null)` is 0, so a bare comparison would select Seat 0 when nothing is selected.
  const isSelectedSeat = (id, selected) => selected != null && Number(id) === Number(selected);
  const px = (parent) => el("g", {class: "seat-map-px", transform: `scale(${1 / camera.scale})`}, parent);
  const slopOf = event => MOVE_SLOP[event.pointerType] || MOVE_SLOP.mouse;
  const startOf = event => ({sx: event.clientX, sy: event.clientY, slop: slopOf(event)});
  // Has the pointer left the press's slop circle? Screen pixels, so it means the
  // same to a hand at any zoom.
  const pulled = (drag, event) => Math.hypot(event.clientX - drag.sx, event.clientY - drag.sy) >= drag.slop;
  const toSvg = (svg, event) => {
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return [point.x, point.y];
  };
  const pointsOf = installation => installation.points || (installation.points = {});
  const authoredPoint = (installation, id) => pointsOf(installation)[id] || pointsOf(installation)[String(id)] || drafts.get(Number(id));
  const shownXY = point => pointFrame[String(point.id)] || [point.x, point.y];
  const pointColour = id => POINT_COLOURS[Math.abs(Number(id)) % POINT_COLOURS.length];
  // Seats drives until something else sends points: a Show step or an outside app.
  const outsideDriver = () => {
    const driver = observed?.driver;
    return driver && driver.source !== "seats" ? driver : null;
  };
  const observedPoints = () => Object.values(observed?.points || {});
  const clock = seconds => new Date(seconds * 1000).toLocaleTimeString("en-GB", {hour12: false});

  function renderDriver() {
    const line = document.getElementById("point-driver");
    if (!line) return;
    const outside = outsideDriver();
    const count = observedPoints().length;
    line.dataset.driver = outside ? outside.source : "seats";
    document.getElementById("point-driver-name").textContent = !outside ? "Seats"
      : outside.source === "show" ? "Show"
      : outside.source === "monitor" ? "Monitor" : `Input ${outside.sender || ""}`;
    document.getElementById("point-driver-detail").textContent = !outside ? ""
      : [observed.live ? `since ${clock(observed.since)}` : `quiet since ${clock(outside.sent_at)}`,
         `${count} point${count === 1 ? "" : "s"}${observed.live ? "" : " held"}`].join(" · ");
    document.getElementById("point-driver-paused").hidden = !outside;
    const take = document.getElementById("point-take-over");
    take.hidden = !outside;
    take.disabled = !observed?.can_take_over;
    for (const id of ["point-add", "point-list", "point-editor"]) {
      document.getElementById(id).toggleAttribute("inert", !!outside);
    }
  }

  // ---- the camera and the screen-sized layout --------------------------------
  // Fit the room into the map's own box (30 px clear on every side). The viewBox
  // always has the box's aspect, so there is no letterboxing and toSvg keeps
  // working at any scale. 4-zoom-pan changes `camera`, then calls layoutMap.
  function fitCamera(svg, W, D) {
    const rect = svg.getBoundingClientRect(), oldBox = scene.box;
    scene.box = [Math.max(rect.width, 1), Math.max(rect.height, 1)];
    const fitted = SpatialCamera.fit(...scene.box, W, D);
    if (camera.fitted) Object.assign(camera, fitted);
    else {
      if (oldBox.some((v, i) => Math.abs(v - scene.box[i]) > .01)) {
        stopCamera();
        // A resize keeps the zoom relative to Fit and the same room centre.
        const centre = SpatialCamera.toRoom(camera, oldBox[0] / 2, oldBox[1] / 2);
        const ratio = camera.scale / SpatialCamera.fit(...oldBox, W, D).scale;
        const {min, max} = SpatialCamera.limits(...scene.box, W, D);
        camera.scale = Math.min(Math.max(fitted.scale * ratio, min), max);
        camera.offset = centre.map((v, i) => v - scene.box[i] / camera.scale / 2);
      }
      Object.assign(camera, SpatialCamera.constrain(camera, ...scene.box, W, D));
    }
  }

  // Set everything that depends on the camera: the viewBox, the scale of every
  // pixel group, each marker's size, and which numerals and labels show. It
  // never rebuilds a node.
  function layoutMap(svg) {
    const [boxW, boxH] = scene.box;
    const {min, max} = SpatialCamera.limits(boxW, boxH, scene.W, scene.D);
    for (const [id, disabled] of [["map-fit", camera.scale <= min * 1.001],
      ["map-zoom-out", camera.scale <= min * 1.001], ["map-zoom-in", camera.scale >= max * .999]]) {
      const button = document.getElementById(id);
      if (button) button.disabled = disabled;
    }
    svg.setAttribute("viewBox", SpatialCamera.viewBox(camera, boxW, boxH).join(" "));
    const u = 1 / camera.scale;
    for (const group of svg.querySelectorAll(".seat-map-px")) group.setAttribute("transform", `scale(${u})`);
    const base = SpatialCamera.markerSize(scene.gap, camera.scale);
    const level = SpatialCamera.level(scene.gap, camera.scale, base, scene.wide);
    svg.dataset.level = level;
    const markers = [], labels = [];
    for (const seat of scene.seats) {
      const size = SpatialCamera.shownSize(SpatialCamera.fitSize(base, seat.near, camera.scale), seat.big);
      const radius = size / 2;
      const numberPx = size >= SpatialCamera.SELECTED_MIN ? NUMBER_PX.big : NUMBER_PX.small;
      for (const item of seat.elements) {
        item.size = size;
        item.dot.setAttribute("r", radius);
        item.hit.setAttribute("r", reachOf(size));
        item.ring?.setAttribute("r", radius + SELECTED_RING);
        item.halo?.setAttribute("r", radius + HALO_GAP);
        item.pulse?.setAttribute("r", radius + 6);
        for (const {circle, rail} of item.rails) circle.setAttribute("r", radius + RAIL_GAP + rail * RAIL_STEP);
        item.number.style.fontSize = `${numberPx}px`;
        item.number.setAttribute("y", numberPx * 0.36);
        item.number.style.display = level === "dots" && !seat.big ? "none" : "";
        const [x, y] = SpatialCamera.toScreen(camera, item.x, item.y);
        if (x < -40 || y < -40 || x > boxW + 40 || y > boxH + 40) {
          if (item.text) item.text.style.display = "none";
          if (item.plate) item.plate.style.display = "none";
          continue;
        }
        markers.push({id: seat.id, x, y, size});
        if (item.text) {
          item.text.setAttribute("y", radius + 12);
          if (item.plate) {
            item.text.style.display = "";
            const box = item.text.getBBox();
            Object.entries({x: box.x - 4, y: box.y - 2, width: box.width + 8, height: box.height + 4})
              .forEach(([key, value]) => item.plate.setAttribute(key, value));
          }
          labels.push({id: seat.id, x, y, size, big: seat.big, node: item.text, plate: item.plate,
                       text: seat.subLine && seat.subLine.length > seat.label.length ? seat.subLine : seat.label,
                       lines: seat.subLine ? 2 : 1});
        }
      }
    }
    // Below the labels level only the selected Seat carries one.
    const candidates = labels.filter(label => label.big || level === "labels");
    const shown = new Set(SpatialCamera.placeLabels(markers, candidates));
    for (const label of labels) {
      label.node.style.display = shown.has(label.id) ? "" : "none";
      if (label.plate) label.plate.style.display = label.node.style.display;
    }
  }

  const cameraArgs = () => [...scene.box, scene.W, scene.D];
  const stopCamera = () => { cancelAnimationFrame(cameraFrame); cameraFrame = 0; };
  function applyCamera(svg, next, fitted = false) {
    const {min} = SpatialCamera.limits(...cameraArgs());
    Object.assign(camera, SpatialCamera.constrain(next, ...cameraArgs()),
      {fitted: fitted || Math.abs(next.scale - min) < 1e-8});
    layoutMap(svg);
  }
  function zoomMap(svg, x, y, factor) {
    stopCamera();
    const rect = svg.getBoundingClientRect();
    applyCamera(svg, SpatialCamera.zoomAt(camera, x - rect.left, y - rect.top, factor, ...cameraArgs()));
  }
  function animateCamera(svg, target, fitted = false) {
    stopCamera();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
      applyCamera(svg, target, fitted); return;
    }
    const from = {scale: camera.scale, offset: camera.offset.slice()}, start = performance.now();
    const centre = state => state.offset.map((v, i) => v + scene.box[i] / state.scale / 2);
    const a = centre(from), b = centre(target);
    const step = now => {
      const t = Math.min((now - start) / 200, 1), ease = 1 - Math.pow(1 - t, 3);
      const scale = from.scale * Math.pow(target.scale / from.scale, ease);
      applyCamera(svg, {scale, offset: a.map((v, i) =>
        v + (b[i] - v) * ease - scene.box[i] / scale / 2)}, t === 1 && fitted);
      cameraFrame = t < 1 ? requestAnimationFrame(step) : 0;
    };
    cameraFrame = requestAnimationFrame(step);
  }
  function fitMap(svg) {
    animateCamera(svg, SpatialCamera.fit(...cameraArgs()), true);
  }
  function stepZoom(svg, factor) {
    const [w, h] = scene.box;
    animateCamera(svg, SpatialCamera.zoomAt(camera, w / 2, h / 2, factor, ...cameraArgs()));
  }
  function bindCameraControls(svg) {
    const label = "Seats map. Arrows focus a Seat; Enter or Space selects. Plus and minus zoom; 0 fits the room.";
    if (svg.getAttribute("aria-label") !== label) svg.setAttribute("aria-label", label);
    for (const [id, action, tip] of [
      ["map-zoom-in", () => stepZoom(svg, 1.5), "Zoom in (+)"],
      ["map-zoom-out", () => stepZoom(svg, 1 / 1.5), "Zoom out (-)"],
      ["map-fit", () => fitMap(svg), "Fit the whole room (0)"]]) {
      const button = document.getElementById(id);
      if (!button) continue;
      button.onclick = action;
      if (!button.dataset.seatMapTip && window.Tip) {
        Tip.attach(button, tip, {control: true}); button.dataset.seatMapTip = "1";
      }
    }
  }

  function moveSeatDrag(svg, event) {
    let [x, y] = toSvg(svg, event);
    x = Math.min(Math.max(x, 0), scene.W); y = Math.min(Math.max(y, 0), scene.D);
    seatDrag.pointer = {clientX: event.clientX, clientY: event.clientY};
    seatDrag.overTray = overTray(event);
    markTray(true, seatDrag.overTray);
    seatDrag.at = [x, y];
    seatDrag.g.setAttribute("transform", `translate(${x} ${y})`);
  }
  function stopEdge() { cancelAnimationFrame(edgeFrame); edgeFrame = 0; }
  function edgePan(svg, then = performance.now()) {
    const step = now => {
      if (!seatDrag?.moved) { edgeFrame = 0; return; }
      const pointer = seatDrag.pointer, r = svg.getBoundingClientRect();
      const speed = (p, low, high) => p < low + 36 ? -Math.min(1, (low + 36 - p) / 36)
        : p > high - 36 ? Math.min(1, (p - high + 36) / 36) : 0;
      const dt = Math.min(now - then, 40); then = now;
      if (pointer && !overTray(pointer)) {
        const dx = speed(pointer.clientX, r.left, r.right) * dt * .45;
        const dy = speed(pointer.clientY, r.top, r.bottom) * dt * .45;
        if (dx || dy) {
          applyCamera(svg, SpatialCamera.pan(camera, -dx, -dy, ...cameraArgs()));
          moveSeatDrag(svg, pointer);
        }
      }
      edgeFrame = requestAnimationFrame(step);
    };
    edgeFrame = requestAnimationFrame(step);
  }

  const reachOf = size => Math.max(size / 2 + HIT_REACH, HIT_MIN);

  // The Seat element under a press: the nearest marker within reach of it (12 px
  // past its edge, 13 px at least), so hit areas that overlap in a dense room
  // never hand a press to the wrong Seat, and a near miss still selects. Null
  // when nothing is in reach.
  function pickElement(svg, event) {
    const rect = svg.getBoundingClientRect();
    const x = event.clientX - rect.left, y = event.clientY - rect.top;
    let best = null, nearest = Infinity;
    for (const seat of scene.seats) {
      for (const item of seat.elements) {
        const [sx, sy] = SpatialCamera.toScreen(camera, item.x, item.y);
        const distance = Math.hypot(sx - x, sy - y);
        if (distance <= reachOf(item.size) && distance < nearest) { best = {seat, item, distance}; nearest = distance; }
      }
    }
    return best;
  }

  // Refit when the map's box changes size (a window resize, a tab becoming visible).
  function watchBox(svg) {
    if (svg.dataset.seatMapWatched || typeof ResizeObserver === "undefined") return;
    svg.dataset.seatMapWatched = "1";
    new ResizeObserver(() => {
      if (!last) return;
      fitCamera(svg, scene.W, scene.D);
      layoutMap(svg);
      runPendingReveal(svg);
    }).observe(svg);
  }

  // How far apart Seats draw is a property of the room, not of the camera.
  function measureScene() {
    const elements = [];
    for (const seat of scene.seats) for (const item of seat.elements) elements.push({id: seat.id, x: item.x, y: item.y});
    scene.gap = SpatialCamera.spacing(elements, scene.W, scene.D);
    // Each Seat's nearest neighbour, for the cap that keeps markers from overlapping.
    const nearest = SpatialCamera.nearestDistances(elements);
    let at = 0;
    for (const seat of scene.seats) {
      seat.near = Infinity;
      for (const item of seat.elements) { seat.near = Math.min(seat.near, nearest[at]); at += 1; }
    }
    scene.wide = scene.seats.some(seat => seat.id > 99);
  }

  // Roving tabindex: Tab enters at the selected Seat; arrows can focus another
  // without selecting it. The listener remains a separate keyboard control.
  function syncSeatFocus(svg, selected) {
    const active = document.activeElement?.closest?.("g[data-seat-id]");
    const id = active && svg.contains(active) ? Number(active.dataset.seatId)
      : selected != null && seatNodes.has(Number(selected)) ? Number(selected)
      : seatNodes.has(focusedSeat) ? focusedSeat : scene.seats[0]?.id;
    focusedSeat = id ?? null;
    for (const seat of scene.seats) {
      const value = seat.id === id ? "0" : "-1";
      if (seat.node.getAttribute("tabindex") !== value) seat.node.setAttribute("tabindex", value);
    }
    const value = seatNodes.size ? "-1" : "0";
    if (svg.getAttribute("tabindex") !== value) svg.setAttribute("tabindex", value);
  }

  function render(installation, selected, select, ws, groupView={}) {
    last = [installation, selected, select, ws, groupView];
    if (seatDrag || pointDrag || listenerDrag || headingDrag || rangeDrag || chipDrag || panDrag || pinchDrag) return;
    const svg = document.getElementById("spatial");
    if (!svg) return;
    const room = installation.room || {width: 10, depth: 8};
    const W = Number(room.width) || 10, D = Number(room.depth) || 8;
    const seats = Object.values(installation.seats || {}).sort((a,b)=>Number(a.id)-Number(b.id));
    const fresh = !map || map.svg !== svg;
    if (fresh) {
      seatNodes.clear();
      for (const key of Object.keys(signatures)) delete signatures[key];
      svg.replaceChildren();
      const defs = el("defs", {}, svg);
      const clip = el("clipPath", {id: "spatial-room-clip"}, defs);
      const clipRect = el("rect", {}, clip);
      const floor = el("rect", {x: 0, y: 0, class: "room"}, svg);
      const origin = el("g", {class: "space-origin"}, svg);
      const originPx = px(origin);
      el("circle", {r: 5}, originPx);
      el("line", {x1: -11, y1: 0, x2: 11, y2: 0}, originPx);
      el("line", {x1: 0, y1: -11, x2: 0, y2: 11}, originPx);
      el("text", {x: 7, y: 12}, originPx).textContent = "0,0";
      const fields = el("g", {class: "point-fields", "clip-path": "url(#spatial-room-clip)"}, svg);
      const seats = el("g", {class: "seat-map-seats"}, svg);
      const handles = el("g", {class: "point-handles", "clip-path": "url(#spatial-room-clip)"}, svg);
      map = {svg, defs, clipRect, floor, origin, fields, seats, handles, observed: new Map()};
    }
    watchBox(svg);
    svg.querySelector("g[data-listener].scrubbing")?.classList.remove("scrubbing");
    const roomChanged = changed("room", [W, D, room.origin]);
    if (roomChanged) {
      scene.W = W; scene.D = D;
      for (const node of [map.floor, map.clipRect]) {
        node.setAttribute("width", W); node.setAttribute("height", D);
      }
      const origin = room.origin || [0, 0];
      map.origin.setAttribute("transform", `translate(${origin[0]} ${origin[1]})`);
      fitCamera(svg, W, D);
    }
    if (changed("groupFocus", groupView.focused)) svg.classList.toggle("group-focused", groupView.focused != null);
    const outside = outsideDriver();
    const {defs, fields, handles} = map;
    const devices = installation.devices || {};
    const visibleSlots = (groupView.visibleSlots || groupView.visible || []).slice(0, 4);
    const visibleGroups = visibleSlots.filter(id => id != null).map(Number);
    const focusedGroup = groupView.focused == null ? null : Number(groupView.focused);
    const groupSlots = groupView.slots || [];
    const unplaced = [];
    let selectedNode = null, layoutDirty = roomChanged, geometryDirty = roomChanged;
    const virtualDevices = new Map();
    for (const device of Object.values(devices)) {
      if (device.virtual && !virtualDevices.has(Number(device.seat_id))) virtualDevices.set(Number(device.seat_id), device);
    }
    const present = new Set();
    const entries = [];
    const activeSeatNode = document.activeElement?.closest?.("g[data-seat-id]");
    for (const seat of seats) {
      const d = virtualDevices.get(Number(seat.id)) || devices[seat.bound];
      const occupancy = d?.virtual ? "sim" : d?.online ? "online" : "offline";
      const memberships = (seat.groups || []).map(Number);
      const focusedMember = focusedGroup !== null && memberships.includes(focusedGroup);
      const comparedMember = visibleGroups.some(id => memberships.includes(id));
      const emphasis = focusedGroup !== null ? (focusedMember ? "" : " group-muted")
        : visibleGroups.length && !comparedMember ? " group-dim" : "";
      const membershipNames = memberships.map(id => {
        const group = installation.groups?.[String(id)] || installation.groups?.[id];
        return group ? `${group.name}, g${id}` : `g${id}`;
      });
      // A remembered device isn't in `devices`; name it from the registry, as the
      // Seats list's picker does (dashboard-seats.js).
      const occupantName = deviceName(d, installation)
        || (seat.bound && window.DeviceIdentity ? DeviceIdentity.primary(seat.bound, installation) : "");
      const offline = !!occupantName && occupancy === "offline";
      const deviceLine = occupantName ? (offline ? `${occupantName} · offline` : occupantName) : "unassigned";
      const positions = (seat.positions || []).filter(Array.isArray);
      if (!positions.length) {
        unplaced.push({seat, occupancy, occupantName, deviceLine});
        continue;
      }
      const id = Number(seat.id);
      present.add(id);
      const isSelected = isSelectedSeat(id, selected);
      const isHovered = id === hoveredSeat;
      const pulse = id === pulsingSeat ? pulseUntil : 0;
      const big = isSelected || isHovered || (activeSeatNode === seatNodes.get(id)?.node && !!activeSeatNode);
      const ownName = DEFAULT_NAME.test(String(seat.name || "").trim()) ? "" : String(seat.name || "").trim();
      const labelName = (deviceNames && occupantName) || ownName || (isHovered ? seat.name || `Seat ${id}` : "");
      // The hovered Seat's second label line says who sits there (Bob, 2026-12-08: in the
      // label's own type, at once, rather than a delayed Tip bubble).
      const subLine = !isHovered ? "" : labelName === occupantName ? (offline ? "offline" : "") : deviceLine;
      const geometry = JSON.stringify(positions);
      const drawing = JSON.stringify([geometry, big, isSelected, pulse, visibleSlots, focusedGroup, groupSlots, memberships, labelName, subLine]);
      const appearance = JSON.stringify([occupancy, isSelected, isHovered, emphasis, d?.uid, occupantName, membershipNames, seat.name]);
      let entry = seatNodes.get(id);
      if (!entry) {
        const node = el("g", {"data-seat-id": id, tabindex: "-1", role: "button"}, map.seats);
        entry = {id, node, elements: []};
        seatNodes.set(id, entry);
      }
      const node = entry.node;
      if (entry.appearance !== appearance) {
        node.setAttribute("class", `node ${occupancy}${isSelected ? " selected" : ""}${isHovered ? " seat-map-hover" : ""}${emphasis}`);
        node.setAttribute("data-uid", d?.uid || "");
        node.setAttribute("aria-label", `Seat ${id}, ${occupantName ? `${occupantName}${offline ? ", offline" : ""}` : "unassigned"}; ${membershipNames.join("; ") || "no groups"}`);
        entry.appearance = appearance;
      }
      if (entry.geometry !== geometry) geometryDirty = true;
      if (entry.drawing !== drawing) {
        node.replaceChildren();
        entry.elements = [];
        entry.big = big; entry.label = ""; entry.subLine = "";
        entry.geometry = geometry; entry.drawing = drawing;
        layoutDirty = true;
        if (positions.length > 1) {
          el("line", {x1: positions[0][0], y1: positions[0][1],
                      x2: positions[1][0], y2: positions[1][1], class: "pair"}, node);
        }
        positions.forEach((position, index) => {
          const g = el("g", {class: "element", "data-element": index,
                             transform: `translate(${position[0]} ${position[1]})`}, node);
          const pin = px(g);
          const item = {index, g, x: Number(position[0]), y: Number(position[1]), rails: [], size: 0};
          item.hit = el("circle", {class: "element-hit", fill: "transparent", "data-point": index}, pin);
          if (isSelected) {
            item.halo = el("circle", {class: "seat-map-halo"}, pin);
            item.ring = el("circle", {class: "seat-map-ring"}, pin);
          }
          if (pulse) item.pulse = el("circle", {class: "seat-map-pulse"}, pin);
          visibleSlots.forEach((rawGroupId, railIndex) => {
            if (rawGroupId == null) return;
            const groupId = Number(rawGroupId);
            if (!memberships.includes(groupId)) return;
            const slotStyle = groupSlots[railIndex] || {};
            const classes = `membership-rail slot-${railIndex + 1}${focusedGroup === groupId ? " focused" : ""}`;
            const style = `--group-colour:${slotStyle.colour || "currentColor"}`;
            for (const back of [" back", ""]) {
              const circle = el("circle", {class: `${classes}${back}`, style,
                                           "data-group-id": groupId, "vector-effect": "non-scaling-stroke"}, pin);
              item.rails.push({circle, rail: railIndex});
            }
          });
          item.dot = el("circle", {class: `element-dot ${index === 0 ? "p1" : "p2"}`,
                                   fill: ELEMENT_COLOURS[index % ELEMENT_COLOURS.length],
                                   "fill-opacity": 0.9, "data-point": index}, pin);
          item.number = el("text", {class: "element-number"}, pin);
          item.number.textContent = seat.id;
          if (index === 0 && labelName) {
            entry.label = labelName.length > LABEL_MAX ? `${labelName.slice(0, LABEL_MAX - 1)}…` : labelName;
            item.text = el("text", {class: "seat-device-label"}, pin);
            item.text.textContent = entry.label;
            if (subLine) {
              entry.subLine = subLine;
              // A floor-coloured plate behind the two lines keeps them legible where they
              // cross neighbouring markers; layoutMap sizes it to the text.
              item.plate = el("rect", {class: "seat-label-plate", rx: 4}, pin);
              pin.appendChild(item.text);
              el("tspan", {class: `seat-device-sub${occupantName ? "" : " unassigned"}`, x: 0, dy: "1.2em"},
                 item.text).textContent = subLine;
            }
          }
          entry.elements.push(item);
        });
      }
      entries.push(entry);
      if (isSelected) selectedNode = node;
    }
    for (const [id, entry] of seatNodes) if (!present.has(id)) {
      entry.node.remove(); seatNodes.delete(id); geometryDirty = layoutDirty = true;
    }
    scene.seats = entries;
    if (selectedNode && map.seats.lastElementChild !== selectedNode) map.seats.appendChild(selectedNode);
    const hoveredNode = seatNodes.get(hoveredSeat)?.node;
    if (hoveredNode && hoveredNode !== selectedNode && (selectedNode
      ? hoveredNode.nextElementSibling !== selectedNode : map.seats.lastElementChild !== hoveredNode)) {
      map.seats.insertBefore(hoveredNode, selectedNode);
    }
    syncSeatFocus(svg, selected);

    const listener = installation.listener;
    if (changed("listener", [listener, installation.simulation?.active, W, D])) {
      const keepListenerFocus = !!document.activeElement?.closest?.("g[data-listener]");
      svg.querySelectorAll(".listener-range-field, g[data-listener], #listener-field-gradient").forEach(node => node.remove());
      if (listener && installation.simulation?.active) {
        const diagonal = Math.hypot(W, D);
        const range = clampRange(Number(listener.range) || Math.min(LISTENER_RANGE_DEFAULT, diagonal), diagonal);
        const grad = el("radialGradient", {id: "listener-field-gradient"}, defs);
        el("stop", {offset: "0", class: "listener-stop-in"}, grad);
        el("stop", {offset: "0.55", class: "listener-stop-mid"}, grad);
        el("stop", {offset: "1", class: "listener-stop-out"}, grad);
        // Range reads as a field, not as a line: gradient disc + outline, clipped to
        // the room (Bob 2026-07-21 — the dashed out-of-room arc is retired, nothing
        // draws outside the room). The clip must hang off an *untranslated* wrapper:
        // clipPathUnits is userSpaceOnUse, so it resolves in the referencing
        // element's coordinate system and a translate() here shifts the room window
        // by the listener position. The translate lives on the inner group instead.
        const at = `translate(${listener.x} ${listener.y})`;
        const wrap = el("g", {class: "listener-range-field",
                              "clip-path": "url(#spatial-room-clip)"});
        svg.insertBefore(wrap, fields);
        const placed = el("g", {class: "listener-range-at", transform: at}, wrap);
        el("circle", {r: range, class: "listener-field"}, placed);
        el("circle", {r: range, class: "listener-ring"}, placed);
        const heading = Number(listener.heading) * Math.PI / 180;
        const hx = Math.sin(heading) * LISTENER_HANDLE, hy = -Math.cos(heading) * LISTENER_HANDLE;
        const puck = el("g", {class: "listener-puck", "data-listener": "true", transform: at,
                              tabindex: "0", role: "group",
                              "aria-label": `Listener; heading ${Math.round(Number(listener.heading))} degrees, range ${range} metres`}, svg);
        const g = px(puck);
        // Residual magnitude tick (Bob's ruling 5): the knobbly line survives faintly.
        // It lives in the clipped range group, not the puck — it is a range
        // indication and clips with the ring for consistency.
        el("line", {x1: 0, y1: 0, x2: Math.sin(heading) * range, y2: -Math.cos(heading) * range,
                    class: "listener-tick"}, placed);
        el("line", {x1: 0, y1: 0, x2: hx, y2: hy, class: "listener-heading"}, g);
        el("circle", {cx: hx, cy: hy, r: 8, class: "listener-tip"}, g);
        el("circle", {cx: hx, cy: hy, r: 8, class: "listener-tip-hit"}, g);
        el("circle", {r: LISTENER_COLLAR, class: "listener-collar"}, g);
        el("circle", {r: LISTENER_COLLAR, class: "listener-collar-hit"}, g);
        el("circle", {r: 20, class: "listener-body"}, g);
        el("text", {x: 0, y: 5, class: "listener-label"}, g).textContent = "L";
        // Gesture-only value readout, replacing the retired toolbar output. Sits
        // just below the collar so it clears the heading handle at any aim.
        el("text", {x: 0, y: LISTENER_COLLAR + 18, class: "listener-value"}, g);
        paintRange(svg, listener, diagonal, valueLabelGesture, true);
        if (keepListenerFocus) puck.focus({preventScroll: true});
      }

    }
    if (changed("points", [!!outside, pointsOf(installation), selectedPoint])) {
      fields.querySelectorAll("[data-radius-id]").forEach(node => node.remove());
      handles.querySelectorAll("[data-point-id]").forEach(node => node.remove());
      for (const point of outside ? [] : Object.values(pointsOf(installation))) {
        const [x, y] = shownXY(point);
        el("circle", {cx: x, cy: y, r: point.r, class: "point-radius",
          style: `--point-colour:${pointColour(point.id)}`, "data-radius-id": point.id}, fields);
      }
      for (const point of outside ? [] : Object.values(pointsOf(installation))) {
        const [x, y] = shownXY(point);
        const g = el("g", {class: `spatial-point${Number(point.id) === selectedPoint ? " selected" : ""}`,
                           "data-point-id": point.id, transform: `translate(${x} ${y})`,
                           style: `--point-colour:${pointColour(point.id)}`}, handles);
        const handle = px(g);
        el("circle", {r: 12, class: "point-handle"}, handle);
        el("text", {x: 0, y: 3.5, class: "point-label"}, handle).textContent = `P${point.id}`;
      }
    }
    syncObserved(svg);
    if (geometryDirty) measureScene();
    if (layoutDirty || fresh) layoutMap(svg);
    else updateDisplay(installation);
    if (changed("tray", unplaced.map(({seat, occupancy, deviceLine}) => [seat.id, occupancy, deviceLine, isSelectedSeat(seat.id, selected), Number(seat.id) === hoveredSeat]))) renderTray(unplaced, selected);
    if (changed("driver", observed)) renderDriver();
    const takeOver = document.getElementById("point-take-over");
    if (takeOver) takeOver.onclick = () => ws.send("take_over_points", {});
    if (changed("pointList", [pointsOf(installation), selectedPoint])) renderPointList(installation);
    bindMap(svg, W, D);
    bindTray();
    bindPointEditor(installation, ws, W, D);
    if (activeSeatNode?.isConnected && document.activeElement !== activeSeatNode) activeSeatNode.focus({preventScroll: true});
  }

  // ---- the UNPLACED strip: one chip per Seat that has no position -------------
  // Every lookup is guarded: a page with only <svg id="spatial"> has no strip,
  // and a Seat drag must still complete there.
  const trayNode = () => document.getElementById("seat-tray");
  const overTray = event => {
    const tray = trayNode();
    if (!tray) return false;
    const box = tray.getBoundingClientRect();
    return box.width > 0 && box.height > 0
      && event.clientX >= box.left && event.clientX <= box.right
      && event.clientY >= box.top && event.clientY <= box.bottom;
  };
  // The strip lights up for the length of any Seat drag, and brighter while
  // the pointer is over it.
  function markTray(armed, hot) {
    const tray = trayNode();
    if (!tray) return;
    tray.classList.toggle("seat-map-armed", armed);
    tray.classList.toggle("seat-map-drop", armed && hot);
  }
  function renderTray(unplaced, selected) {
    const tray = trayNode();
    if (!tray) return;
    const chips = tray.querySelector(".seat-map-chips") || tray;
    const count = tray.querySelector(".seat-map-count");
    if (count) count.textContent = unplaced.length;
    const focusedId = chips.contains(document.activeElement) ? document.activeElement.dataset?.seatId : null;
    chips.replaceChildren();
    if (focusedId != null) queueMicrotask(() => {
      const again = [...chips.querySelectorAll(".seat-map-chip")].find(c => c.dataset.seatId === focusedId);
      if (again) again.focus({preventScroll: true});
      else if (document.activeElement === document.body) { tray.tabIndex = -1; tray.focus({preventScroll: true}); }
    });
    if (!unplaced.length) {
      const note = document.createElement("span");
      note.className = "seat-map-note";
      note.textContent = TRAY_EMPTY;
      chips.appendChild(note);
      return;
    }
    for (const {seat, occupancy, occupantName, deviceLine} of unplaced) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `seat-map-chip${occupancy === "offline" ? " seat-map-offline" : ""}`
        + `${isSelectedSeat(seat.id, selected) ? " seat-map-selected" : ""}`
        + `${Number(seat.id) === hoveredSeat ? " seat-map-hover" : ""}`;
      chip.dataset.seatId = seat.id;
      chip.textContent = seat.id;
      chip.setAttribute("aria-label", `Seat ${seat.id}${occupantName ? `, ${occupantName}` : ""}, unplaced`);
      chip.setAttribute("aria-pressed", isSelectedSeat(seat.id, selected) ? "true" : "false");
      if (window.Tip) Tip.attach(chip, deviceLine, {control: true, instant: true});
      chips.appendChild(chip);
    }
  }
  // A chip drop counts only over the map's own box; anywhere else leaves the Seat unplaced.
  const overMap = (svg, event) => {
    const box = svg.getBoundingClientRect();
    return event.clientX >= box.left && event.clientX <= box.right
      && event.clientY >= box.top && event.clientY <= box.bottom;
  };
  function endChipDrag(event, cancelled) {
    const drag = chipDrag;
    if (!drag) return;
    chipDrag = null;
    drag.ghost?.remove();
    markTray(false, false);
    if (!last) return;
    const [installation, , select, ws] = last;
    const svg = document.getElementById("spatial");
    const room = installation.room || {width: 10, depth: 8};
    const W = Number(room.width) || 10, D = Number(room.depth) || 8;
    if (cancelled) { render(...last); return; }
    if (!drag.moved) { select(drag.seatId, "tray"); render(...last); return; }
    const seat = installation.seats?.[String(drag.seatId)] || installation.seats?.[drag.seatId];
    // A drop on the strip puts the Seat back where it was; one anywhere else
    // lands in the room, on the nearest wall when it is outside.
    if (seat && svg && !overTray(event) && overMap(svg, event)) {
      let [x, y] = toSvg(svg, event);
      x = Math.min(Math.max(round(x), 0), W); y = Math.min(Math.max(round(y), 0), D);
      const positions = [[x, y]];
      seat.positions = positions;
      ws.send("update_seat", {id: seat.id, positions});
      select(drag.seatId, "tray");
    }
    render(...last);
  }
  function bindTray() {
    const tray = trayNode();
    if (!tray || tray.dataset.bound) return;
    tray.dataset.bound = "1";
    tray.onpointerdown = event => {
      const chip = event.target.closest?.(".seat-map-chip");
      if (!chip || !last || event.button > 0) return;
      chipDrag = {seatId: Number(chip.dataset.seatId), sx: event.clientX, sy: event.clientY, moved: false,
                  slop: CHIP_SLOP[event.pointerType] || CHIP_SLOP.mouse, ghost: null};
      chip.setPointerCapture(event.pointerId);
      event.preventDefault();
    };
    tray.onpointermove = event => {
      if (!chipDrag) return;
      if (!chipDrag.moved) {
        if (Math.hypot(event.clientX - chipDrag.sx, event.clientY - chipDrag.sy) < chipDrag.slop) return;
        chipDrag.moved = true;
        const ghost = document.createElement("div");
        ghost.className = "seat-map-chip seat-map-ghost";
        ghost.textContent = chipDrag.seatId;
        document.body.appendChild(ghost);
        chipDrag.ghost = ghost;
        window.Tip?.hide();
      }
      const over = overTray(event);
      chipDrag.ghost.style.transform = `translate(${event.clientX}px, ${event.clientY}px)`;
      chipDrag.ghost.classList.toggle("seat-map-off", over);
      markTray(true, over);
    };
    tray.onpointerup = event => endChipDrag(event, false);
    tray.onpointercancel = event => endChipDrag(event, true);
    // Capture can go without a cancel (the window loses focus mid-drag, the chip
    // is replaced). Without this the drag never ends: `chipDrag` stays set,
    // render() returns early for good and the ghost stays on the page. After a
    // pointerup `chipDrag` is already null, so this is then a no-op.
    tray.onlostpointercapture = event => endChipDrag(event, true);
    tray.onkeydown = event => {
      const chip = event.target.closest?.(".seat-map-chip");
      if (!chip || !last || !["Enter", " "].includes(event.key)) return;
      event.preventDefault();
      last[2](Number(chip.dataset.seatId), "tray");
    };
  }

  // Clamp kept at the room diagonal (Bob's ruling 2) — matches state.py:733, so
  // this stitch touches no server code.
  const clampRange = (value, diagonal) =>
    round(Math.min(Math.max(Number(value) || LISTENER_RANGE_MIN, LISTENER_RANGE_MIN), diagonal));

  // One placement path for the listener: the puck and the clipped range group
  // carry the same translate, so render, drag and paintRange can never disagree
  // (the range field used to lag a drag until the next re-render).
  function placeListener(svg, listener) {
    const at = `translate(${listener.x} ${listener.y})`;
    svg.querySelector(".listener-puck")?.setAttribute("transform", at);
    svg.querySelector(".listener-range-at")?.setAttribute("transform", at);
  }

  // With the toolbar retired (26-listener-range-fixes/02) the puck's aria-label is
  // the ONLY textual statement of heading and range, so it has to track every
  // gesture rather than only the render. The on-canvas label shows the value being
  // changed, and only while the gesture is live.
  function describeListener(svg, listener, diagonal, gesture, replay = false) {
    const puck = svg.querySelector(".listener-puck");
    if (!puck) return;
    const range = clampRange(listener.range, diagonal);
    const heading = Math.round(Number(listener.heading));
    puck.setAttribute("aria-label",
      `Listener; heading ${heading} degrees, range ${range} metres,`
      + ` position ${round(listener.x)}, ${round(listener.y)} metres`);
    const label = puck.querySelector(".listener-value");
    if (!label) return;
    const atMax = range >= round(diagonal) - 0.005;
    if (gesture === "range") label.textContent = `${range.toFixed(2)} m${atMax ? " (max)" : ""}`;
    else if (gesture === "heading") label.textContent = `${heading}°`;
    else if (gesture === "move") label.textContent = `${round(listener.x)}, ${round(listener.y)} m`;
    // The wheel and the arrow keys have no end event, so the label fades on a
    // deadline. A *replay* (a re-render redrawing a still-live label) must not
    // push that deadline out, or the heartbeat keeps the label up forever.
    if (gesture && !replay) valueLabelGesture = gesture;
    const live = !!gesture && (!replay || Date.now() < valueLabelUntil);
    puck.classList.toggle("gesturing", live);
    if (gesture && !replay) {
      valueLabelUntil = Date.now() + 900;
      clearTimeout(valueLabelTimer);
      valueLabelTimer = setTimeout(() => {
        valueLabelGesture = null;
        svg.querySelector(".listener-puck")?.classList.remove("gesturing");
      }, 900);
    }
  }

  // Live repaint of the range field/outline/tick, shared by the scrub, the wheel
  // and the keys.
  function paintRange(svg, listener, diagonal, gesture = null, replay = false) {
    const range = clampRange(listener.range, diagonal);
    const atMax = range >= round(diagonal) - 0.005;
    placeListener(svg, listener);
    ["listener-field", "listener-ring"].forEach(cls => {
      const node = svg.querySelector(`.${cls}`);
      if (!node) return;
      node.setAttribute("r", range);
      node.classList.toggle("at-max", atMax && cls !== "listener-field");
    });
    const heading = Number(listener.heading) * Math.PI / 180;
    const tick = svg.querySelector(".listener-tick");
    if (tick) {
      tick.setAttribute("x2", Math.sin(heading) * range);
      tick.setAttribute("y2", -Math.cos(heading) * range);
    }
    describeListener(svg, listener, diagonal, gesture, replay);
  }

  function paintHeading(group, listener) {
    const heading = Number(listener.heading) * Math.PI / 180;
    const hx = Math.sin(heading) * LISTENER_HANDLE, hy = -Math.cos(heading) * LISTENER_HANDLE;
    group.querySelector(".listener-heading").setAttribute("x2", hx);
    group.querySelector(".listener-heading").setAttribute("y2", hy);
    group.querySelectorAll(".listener-tip, .listener-tip-hit").forEach(node => {
      node.setAttribute("cx", hx); node.setAttribute("cy", hy);
    });
  }

  function sendListener(ws, listener, final) {
    const now = performance.now();
    if (!final && now - lastListenerSend < 40) return;
    lastListenerSend = now;
    ws.send("set_listener", clone(listener));
  }

  // Range nudge shared by wheel, arrow keys and double-click reset.
  function nudgeRange(svg, delta, W, D) {
    const [installation, , , ws] = last;
    const listener = installation.listener;
    if (!listener || !installation.simulation?.active) return;
    const diagonal = Math.hypot(W, D);
    listener.range = clampRange(Number(listener.range) + delta, diagonal);
    paintRange(svg, listener, diagonal, "range");
    sendListener(ws, listener, true);
  }

  function revealFocusedSeat(svg, id, margin = 36, animate = false) {
    const seat = seatNodes.get(id);
    if (!seat?.elements.length) return;
    const inside = item => {
      const [x, y] = SpatialCamera.toScreen(camera, item.x, item.y);
      return x >= margin && y >= margin && x <= scene.box[0] - margin && y <= scene.box[1] - margin;
    };
    if (seat.elements.some(inside)) return;
    const centre = SpatialCamera.toRoom(camera, scene.box[0] / 2, scene.box[1] / 2);
    const item = seat.elements.reduce((a, b) => Math.hypot(a.x - centre[0], a.y - centre[1]) <=
      Math.hypot(b.x - centre[0], b.y - centre[1]) ? a : b);
    const offset = camera.offset.slice();
    for (const [axis, value] of [item.x, item.y].entries()) {
      const low = value - (scene.box[axis] - margin) / camera.scale;
      const high = value - margin / camera.scale;
      offset[axis] = Math.min(Math.max(offset[axis], low), high);
    }
    if (animate) animateCamera(svg, {scale: camera.scale, offset});
    else { stopCamera(); applyCamera(svg, {scale: camera.scale, offset}); }
  }

  // Scroll only this component's box: scrollIntoView can also move the page.
  function scrollWithin(box, node) {
    if (!box || !node) return;
    const bounds = box.getBoundingClientRect(), rect = node.getBoundingClientRect();
    const top = bounds.top + box.clientTop, left = bounds.left + box.clientLeft;
    if (rect.top < top) box.scrollTop += rect.top - top;
    else if (rect.bottom > top + box.clientHeight) box.scrollTop += rect.bottom - top - box.clientHeight;
    if (rect.left < left) box.scrollLeft += rect.left - left;
    else if (rect.right > left + box.clientWidth) box.scrollLeft += rect.right - left - box.clientWidth;
  }
  function setHover(id) {
    const next = id == null ? null : Number(id);
    if (hoveredSeat === next) return;
    hoveredSeat = next;
    document.querySelectorAll("#assigned .device-row[data-seat-id]").forEach(row =>
      row.classList.toggle("seat-map-hover", Number(row.dataset.seatId) === next));
    if (last) render(...last);
  }
  function pulseSeat(id) {
    clearTimeout(pulseTimer);
    pulsingSeat = Number(id); pulseUntil = performance.now() + 1500;
    if (last) render(...last);
    pulseTimer = setTimeout(() => {
      pulsingSeat = null; pulseUntil = 0;
      if (last) render(...last);
    }, 1500);
  }
  // A hidden Seats tab gives the map a 1 x 1 px box: a reveal then would aim at nothing and the
  // pulse would play unseen. Remember the Seat and run both once the box has its size.
  const boxIsDegenerate = svg => {
    const rect = svg.getBoundingClientRect();
    return rect.width <= 1 || rect.height <= 1;
  };
  let pendingReveal = null;
  function runPendingReveal(svg) {
    if (pendingReveal == null || boxIsDegenerate(svg)) return;
    const id = pendingReveal;
    pendingReveal = null;
    if (!seatNodes.has(id)) return;
    revealFocusedSeat(svg, id, 46, true); pulseSeat(id);
  }
  function selectionChanged(id, from) {
    if (id == null) return;
    const svg = document.getElementById("spatial");
    if (seatNodes.has(Number(id))) {
      if (svg && from !== "map") {
        if (boxIsDegenerate(svg)) { pendingReveal = Number(id); return; }
        pendingReveal = null;
        revealFocusedSeat(svg, Number(id), 46, true); pulseSeat(id);
      }
    } else {
      const chip = trayNode()?.querySelector(`.seat-map-chip[data-seat-id="${Number(id)}"]`);
      scrollWithin(chip?.parentElement, chip);
    }
  }
  function showOnMap(id) {
    if (id == null) return;
    const svg = document.getElementById("spatial"), seat = seatNodes.get(Number(id));
    if (!svg || !seat?.elements.length) return;
    const {min, max} = SpatialCamera.limits(...cameraArgs());
    const scale = Math.min(max, Math.max(camera.scale, min * 1.5, 90 / scene.gap));
    const item = seat.elements[0];
    animateCamera(svg, {scale, offset: [item.x - scene.box[0] / scale / 2, item.y - scene.box[1] / scale / 2]});
    pulseSeat(id);
  }

  function bindMap(svg, W, D) {
    bindCameraControls(svg);
    if (!svg.dataset.seatMapHoverBound) {
      svg.dataset.seatMapHoverBound = "1";
      // A drawing change replaces descendants under a retained Seat root.
      // Its old pointerout may no longer bubble through the SVG or list, so
      // resolve both surfaces at the document, including moves onto empty space.
      const linkHover = event => {
        const node = event.target.closest?.("#assigned .device-row[data-seat-id], #spatial g[data-seat-id]");
        setHover(node ? Number(node.dataset.seatId) : null);
      };
      document.addEventListener("pointerover", linkHover);
      document.addEventListener("pointermove", linkHover);
      document.addEventListener("pointerout", event => { if (!event.relatedTarget) setHover(null); });
    }
    if (!svg.dataset.seatMapFocusBound) {
      svg.dataset.seatMapFocusBound = "1";
      svg.addEventListener("focusin", event => {
        const node = event.target.closest?.("g[data-seat-id]");
        if (!node) return;
        focusedSeat = Number(node.dataset.seatId);
        render(...last);
        revealFocusedSeat(svg, focusedSeat);
      });
      svg.addEventListener("focusout", event => {
        if (event.target.closest?.("g[data-seat-id]")) queueMicrotask(() => {
          if (last && !document.activeElement?.closest?.("g[data-seat-id]")) render(...last);
        });
      });
    }
    svg.onkeydown = event => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;   // the browser's own zoom and navigation
      if (["+", "=", "-", "_", "0"].includes(event.key)) {
        event.preventDefault();
        if (event.key === "0") fitMap(svg);
        else stepZoom(svg, ["+", "="].includes(event.key) ? 1.5 : 1 / 1.5);
        return;
      }
      const puck = event.target.closest?.("g[data-listener]");
      if (puck && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
        event.preventDefault();
        const listener = last[0].listener;
        if (event.key === "ArrowUp" || event.key === "ArrowDown") {
          const step = (event.shiftKey ? 1 : 0.1) * (event.key === "ArrowUp" ? 1 : -1);
          nudgeRange(svg, step, W, D);
        } else {
          const step = (event.shiftKey ? 15 : 1) * (event.key === "ArrowRight" ? 1 : -1);
          listener.heading = round(((Number(listener.heading) + step) % 360 + 360) % 360);
          paintHeading(puck, listener);
          paintRange(svg, listener, Math.hypot(W, D), "heading");
          sendListener(last[3], listener, true);
        }
        return;
      }
      if (puck) return;
      if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
        event.preventDefault();
        const elements = [];
        for (const seat of scene.seats) for (const item of seat.elements) elements.push({id: seat.id, x: item.x, y: item.y});
        const next = SpatialCamera.nearestInDirection(elements, focusedSeat, event.key);
        seatNodes.get(next)?.node.focus({preventScroll: true});
        return;
      }
      if (!["Enter", " "].includes(event.key)) return;
      const node = event.target.closest("g[data-seat-id]");
      if (!node) return;
      event.preventDefault();
      last[2](Number(node.dataset.seatId), "map");
    };
    svg.onwheel = event => {
      if (event.target.closest?.("g[data-listener]")) {
        event.preventDefault();
        const step = (event.shiftKey ? 0.05 : 0.25) * (event.deltaY < 0 ? 1 : -1);
        nudgeRange(svg, step, W, D); return;
      }
      if (Spatial.dragging) return;
      const {min} = SpatialCamera.limits(...cameraArgs());
      if (event.deltaY > 0 && camera.scale <= min * 1.001) return;
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? scene.box[1] : 1;
      zoomMap(svg, event.clientX, event.clientY, Math.exp(-event.deltaY * unit * (event.ctrlKey ? .01 : .0022)));
    };
    svg.ondblclick = event => {
      if (!event.target.closest?.(".listener-collar-hit, .listener-collar")) return;
      const listener = last[0].listener;
      const diagonal = Math.hypot(W, D);
      listener.range = clampRange(LISTENER_RANGE_DEFAULT, diagonal);
      paintRange(svg, listener, diagonal, "range");
      sendListener(last[3], listener, true);
    };
    // Floor clicks are handled on pointerup so a pan can never place a Seat.
    svg.onclick = null;
    svg.onpointerdown = event => {
      if (event.button > 0) return;
      stopCamera();
      pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
      if (pointers.size === 2) {
        stopEdge(); markTray(false, false);
        rangeDrag?.group.classList.remove("scrubbing");
        seatDrag = pointDrag = listenerDrag = headingDrag = rangeDrag = panDrag = null;
        const [a, b] = [...pointers.values()];
        pinchDrag = {distance: Math.hypot(a.x - b.x, a.y - b.y),
          x: (a.x + b.x) / 2, y: (a.y + b.y) / 2};
        svg.setPointerCapture(event.pointerId); event.preventDefault(); return;
      }
      if (pinchDrag || pointers.size > 2) return;
      if (!event.target.closest("g[data-listener]")) svg.focus({preventScroll: true});
      const collar = event.target.closest(".listener-collar-hit, .listener-collar");
      if (collar) {
        const group = collar.closest("g[data-listener]");
        const listener = last[0].listener;
        const [x, y] = toSvg(svg, event);
        // Grab axis: the radial direction the collar was pressed on. Travel is
        // read as SIGNED distance along it, so pulling in past the dot keeps
        // shrinking instead of bottoming out at the collar radius.
        const dx = x - listener.x, dy = y - listener.y;
        const length = Math.hypot(dx, dy) || 1;
        const axis = [dx / length, dy / length];
        rangeDrag = {group, axis, from: dx * axis[0] + dy * axis[1],
                     range: clampRange(listener.range, Math.hypot(W, D))};
        group.classList.add("scrubbing");
        svg.setPointerCapture(event.pointerId);
        event.preventDefault();
        return;
      }
      const headingHandle = event.target.closest(".listener-tip, .listener-tip-hit");
      if (headingHandle) {
        headingDrag = {group: headingHandle.closest("g[data-listener]")};
        svg.setPointerCapture(event.pointerId);
        event.preventDefault();
        return;
      }
      const listenerGroup = event.target.closest("g[data-listener]");
      if (listenerGroup) {
        listenerDrag = {group: listenerGroup, ...startOf(event), moved: false};
        svg.setPointerCapture(event.pointerId);
        event.preventDefault();
        return;
      }
      const pointGroup = event.target.closest("g[data-point-id]");
      if (pointGroup) {
        const id = Number(pointGroup.dataset.pointId);
        selectedPoint = id;
        pointDrag = {id, group: pointGroup, ...startOf(event), moved: false};
        svg.setPointerCapture(event.pointerId);
        bindPointEditor(last[0], last[3], W, D);
        event.preventDefault();
        return;
      }
      const picked = pickElement(svg, event);
      let seatId, index, element, outer = false;
      if (picked) { seatId = picked.seat.id; index = picked.item.index; element = picked.item.g;
        // A press in the outer reach selects on click but pans on drag.
        outer = picked.distance > picked.item.size / 2 + DRAG_REACH; }
      else {
        // No coordinates to go by (a synthetic event): the circle it landed on.
        const circle = event.target.closest("circle[data-point]");
        const node = circle && circle.closest("g[data-seat-id]");
        element = circle && circle.closest("g.element");
        if (!node || !element) {
          panDrag = {...startOf(event), moved: false, from: {scale: camera.scale, offset: camera.offset.slice()}};
          svg.setPointerCapture(event.pointerId); event.preventDefault(); return;
        }
        seatId = Number(node.dataset.seatId); index = Number(circle.dataset.point);
      }
      // A cancelled drag must restore the latest model even when its position
      // signature is unchanged: the live gesture moved this retained element.
      const entry = seatNodes.get(seatId);
      if (entry) entry.drawing = null;
      seatDrag = {seatId, index, moved:false, outer, g:element, ...startOf(event)};
      svg.setPointerCapture(event.pointerId);
      event.preventDefault();
    };
    svg.onpointermove = event => {
      if (pointers.has(event.pointerId)) pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
      if (pinchDrag) {
        if (pointers.size !== 2) return;
        const [a, b] = [...pointers.values()], x = (a.x + b.x) / 2, y = (a.y + b.y) / 2;
        const distance = Math.hypot(a.x - b.x, a.y - b.y);
        const r = svg.getBoundingClientRect();
        // First move the old midpoint to the new one, then zoom around it.
        const moved = {scale: camera.scale, offset: [
          camera.offset[0] - (x - pinchDrag.x) / camera.scale,
          camera.offset[1] - (y - pinchDrag.y) / camera.scale]};
        applyCamera(svg, SpatialCamera.zoomAt(moved, x - r.left, y - r.top,
          distance / (pinchDrag.distance || distance || 1), ...cameraArgs()));
        pinchDrag = {x, y, distance}; return;
      }
      if (panDrag) {
        if (!panDrag.moved && !pulled(panDrag, event)) return;
        panDrag.moved = true; svg.classList.add("seat-map-panning");
        applyCamera(svg, SpatialCamera.pan(panDrag.from, event.clientX - panDrag.sx,
          event.clientY - panDrag.sy, ...cameraArgs())); return;
      }
      if (rangeDrag) {
        // Relative scrub at 2.5x: only the CHANGE in pointer distance is read, so
        // the pointer never has to sit `range` metres from a listener at the edge.
        const listener = last[0].listener;
        const [x, y] = toSvg(svg, event);
        const distance = (x - listener.x) * rangeDrag.axis[0] + (y - listener.y) * rangeDrag.axis[1];
        const gain = LISTENER_SCRUB_GAIN * (event.shiftKey ? LISTENER_SCRUB_FINE : 1);
        const diagonal = Math.hypot(W, D);
        rangeDrag.range = clampRange(rangeDrag.range + (distance - rangeDrag.from) * gain, diagonal);
        rangeDrag.from = distance;
        listener.range = rangeDrag.range;
        paintRange(svg, listener, diagonal, "range");
        sendListener(last[3], listener, false);
        return;
      }
      if (headingDrag) {
        // Heading only — range is no longer written here (that was the defect).
        const listener = last[0].listener;
        const [x, y] = toSvg(svg, event);
        const dx = x - listener.x, dy = y - listener.y;
        if (Math.hypot(dx, dy) * camera.scale < MOVE_SLOP.mouse) return;
        listener.heading = round((Math.atan2(dx, -dy) * 180 / Math.PI + 360) % 360);
        paintHeading(headingDrag.group, listener);
        paintRange(svg, listener, Math.hypot(W, D), "heading");
        sendListener(last[3], listener, false);
        return;
      }
      if (listenerDrag) {
        let [x, y] = toSvg(svg, event);
        x = Math.min(Math.max(x, 0), W); y = Math.min(Math.max(y, 0), D);
        if (!listenerDrag.moved && !pulled(listenerDrag, event)) return;
        listenerDrag.moved = true;
        listenerDrag.at = [x, y];
        const listener = last[0].listener;
        listener.x = round(x); listener.y = round(y);
        placeListener(svg, listener);
        describeListener(svg, listener, Math.hypot(W, D), "move");
        const now = performance.now();
        if (now - lastListenerSend >= 40) {
          lastListenerSend = now;
          last[3].send("set_listener", clone(listener));
        }
        return;
      }
      if (pointDrag) {
        let [x, y] = toSvg(svg, event);
        x = Math.min(Math.max(x, 0), W); y = Math.min(Math.max(y, 0), D);
        if (!pointDrag.moved && !pulled(pointDrag, event)) return;
        pointDrag.moved = true;
        pointDrag.at = [x, y];
        pointDrag.group.setAttribute("transform", `translate(${x} ${y})`);
        movePoint(pointDrag.id, x, y, false);
        updateDisplay(last[0]);
        return;
      }
      if (!seatDrag) return;
      if (!seatDrag.moved && !pulled(seatDrag, event)) return;
      if (!seatDrag.moved && seatDrag.outer) {
        // Past the slop from the outer reach: pan, and leave the Seat where it is.
        panDrag = {sx: seatDrag.sx, sy: seatDrag.sy, slop: seatDrag.slop, moved: false,
                   from: {scale: camera.scale, offset: camera.offset.slice()}};
        seatDrag = null;
        svg.onpointermove(event); return;
      }
      seatDrag.moved = true;
      moveSeatDrag(svg, event);
      if (!edgeFrame) edgePan(svg);
    };
    svg.onpointerup = event => {
      pointers.delete(event.pointerId);
      if (pinchDrag) {
        if (!pointers.size) { pinchDrag = null; render(...last); }
        return;
      }
      if (panDrag) {
        const drag = panDrag; panDrag = null; svg.classList.remove("seat-map-panning");
        if (!drag.moved) {
          const [installation, selected, , ws] = last;
          const seat = selected == null ? null : installation.seats?.[selected];
          const [x, y] = toSvg(svg, {clientX: drag.sx, clientY: drag.sy});
          if (seat && !(seat.positions || []).length && x >= 0 && x <= W && y >= 0 && y <= D) {
            seat.positions = [[round(x), round(y)]];
            ws.send("update_seat", {id: seat.id, positions: clone(seat.positions)});
          }
        }
        render(...last); return;
      }
      stopEdge();
      if (rangeDrag) {
        rangeDrag.group.classList.remove("scrubbing");
        rangeDrag = null;
        sendListener(last[3], last[0].listener, true);
        render(...last);
        return;
      }
      if (headingDrag) {
        last[3].send("set_listener", clone(last[0].listener));
        headingDrag = null;
        render(...last);
        return;
      }
      if (listenerDrag) {
        if (listenerDrag.moved) last[3].send("set_listener", clone(last[0].listener));
        listenerDrag = null;
        render(...last);
        return;
      }
      if (pointDrag) {
        if (pointDrag.moved && pointDrag.at) movePoint(pointDrag.id, ...pointDrag.at, true);
        pointDrag = null;
        render(...last);
        return;
      }
      if (!seatDrag) return;
      const [installation, , select, ws] = last;
      const seat = installation.seats?.[String(seatDrag.seatId)] || installation.seats?.[seatDrag.seatId];
      if (!seatDrag.moved) {
        const now = performance.now();
        if (seat && seatDrag.seatId === lastClick.seatId && now - lastClick.time < 400) toggleSecondElement(seat, ws, W);
        else select(seatDrag.seatId, "map");
        lastClick = {seatId:seatDrag.seatId, time:now};
      } else if (seat && seatDrag.at) {
        const [x, y] = seatDrag.at;
        const positions = clone(seat.positions || []);
        if (seatDrag.overTray) {
          positions.splice(seatDrag.index, 1);
        } else {
          const pos = [round(x), round(y)];
          positions[seatDrag.index] = pos;
        }
        seat.positions = positions;
        ws.send("update_seat", {id:seat.id, positions});
      }
      seatDrag = null;
      markTray(false, false);
      render(...last);
    };
    svg.onpointercancel = svg.onlostpointercapture = () => {
      pointers.clear();
      if (!(seatDrag || pointDrag || listenerDrag || headingDrag || rangeDrag || panDrag || pinchDrag)) return;
      stopEdge();
      svg.classList.remove("seat-map-panning");
      markTray(false, false);
      // Cancellation is not a click or drop. Release the render guard and
      // redraw the latest snapshot, including any streamed point/listener edits.
      seatDrag = pointDrag = listenerDrag = headingDrag = rangeDrag = panDrag = pinchDrag = null;
      render(...last);
    };
  }

  function movePoint(id, x, y, final) {
    const [installation, , , ws] = last;
    const point = authoredPoint(installation, id);
    if (!point) return;
    point.x = round(x); point.y = round(y);
    pointFrame[String(id)] = [x, y];
    if (point.motion?.type === "bounce") point.motion.origin = [point.x, point.y];
    const now = performance.now();
    if (final || now - lastPointSend >= 40) {
      lastPointSend = now;
      ws.send("set_point", {point: clone(point)});
    }
  }

  function bindPointEditor(installation, ws, W, D) {
    const editor = document.getElementById("point-editor");
    if (!editor) return;
    const active = authoredPoint(installation, selectedPoint);
    editor.hidden = selectedPoint === null || !active;
    if (!editor.hidden) {
      document.getElementById("point-title").textContent = `Point ${selectedPoint}`;
      document.getElementById("point-enabled").checked = !!(pointsOf(installation)[selectedPoint] || pointsOf(installation)[String(selectedPoint)]);
      if (!editor.contains(document.activeElement)) {
        document.getElementById("point-radius").value = active.r;
        document.getElementById("point-falloff").value = active.falloff;
        document.getElementById("point-motion").value = active.motion?.type === "bounce" ? "bounce" : "static";
        document.getElementById("point-vx").value = active.motion?.velocity?.[0] ?? 0.7;
        document.getElementById("point-vy").value = active.motion?.velocity?.[1] ?? 0.45;
      }
      document.getElementById("bounce-fields").hidden = document.getElementById("point-motion").value !== "bounce";
    }
    document.getElementById("point-add").onclick = () => {
      const used = new Set(Object.keys(pointsOf(installation)).map(Number));
      let id = 0; while (used.has(id)) id++;
      const centre = SpatialCamera.toRoom(camera, scene.box[0] / 2, scene.box[1] / 2);
      const point = {id, x: round(Math.min(Math.max(centre[0], 0), W)),
        y: round(Math.min(Math.max(centre[1], 0), D)), r: 3, falloff: 1};
      pointsOf(installation)[id] = point; selectedPoint = id;
      ws.send("set_point", {point: clone(point)}); render(...last);
    };
    if (editor.hidden) return;
    const sendEdit = () => {
      const point = authoredPoint(installation, selectedPoint); if (!point) return;
      const current = shownXY(point);
      point.x = round(current[0]); point.y = round(current[1]);
      pointFrame[String(point.id)] = [point.x, point.y];
      point.r = Number(document.getElementById("point-radius").value);
      point.falloff = Number(document.getElementById("point-falloff").value);
      if (document.getElementById("point-motion").value === "bounce") {
        point.motion = {type: "bounce", origin: [point.x, point.y],
                        velocity: [Number(document.getElementById("point-vx").value),
                                   Number(document.getElementById("point-vy").value)]};
      } else {
        delete point.motion;
        delete pointFrame[String(point.id)];
      }
      drafts.set(Number(point.id), clone(point));
      if (document.getElementById("point-enabled").checked) ws.send("set_point", {point: clone(point)});
      render(...last);
    };
    ["point-radius", "point-falloff", "point-motion", "point-vx", "point-vy"].forEach(id =>
      document.getElementById(id).onchange = sendEdit);
    document.getElementById("point-enabled").onchange = event => {
      const point = authoredPoint(installation, selectedPoint); if (!point) return;
      drafts.set(Number(point.id), clone(point));
      if (event.target.checked) {
        pointsOf(installation)[point.id] = clone(point);
        ws.send("set_point", {point: clone(point)});
      } else {
        delete pointsOf(installation)[point.id]; delete pointsOf(installation)[String(point.id)];
        ws.send("clear_point", {id: point.id});
      }
      render(...last);
    };
    document.getElementById("point-delete").onclick = () => {
      const id = selectedPoint; drafts.delete(id);
      delete pointsOf(installation)[id]; delete pointsOf(installation)[String(id)];
      pointFrame[String(id)] = undefined; selectedPoint = null;
      ws.send("clear_point", {id}); render(...last);
    };
  }

  function renderPointList(installation) {
    const list = document.getElementById("point-list");
    if (!list) return;
    const points = Object.values(pointsOf(installation)).sort((a, b) => Number(a.id) - Number(b.id));
    list.innerHTML = points.map(point => `<button class="point-list-button${Number(point.id) === selectedPoint ? " selected" : ""}" data-point-select="${Number(point.id)}" style="--point-colour:${pointColour(point.id)}"><i></i>Point ${Number(point.id)}</button>`).join("");
    list.querySelectorAll("[data-point-select]").forEach(button => button.onclick = () => {
      selectedPoint = Number(button.dataset.pointSelect);
      render(...last);
    });
  }

  function updateDisplay(installation) {
    const svg = document.getElementById("spatial"); if (!svg) return;
    for (const point of Object.values(pointsOf(installation))) {
      const xy = shownXY(point);
      const group = svg.querySelector(`[data-point-id="${point.id}"]`);
      if (group && !(pointDrag && pointDrag.id === Number(point.id))) group.setAttribute("transform", `translate(${xy[0]} ${xy[1]})`);
      const ring = svg.querySelector(`[data-radius-id="${point.id}"]`);
      if (ring) { ring.setAttribute("cx", xy[0]); ring.setAttribute("cy", xy[1]); ring.setAttribute("r", point.r); }
    }
  }

  function frame(points) {
    pointFrame = points || {};
    if (last) updateDisplay(last[0]);
  }

  // Outside streams send at most 10 snapshots a second. Draw the latest once
  // per animation frame, updating only observed marks even while a drag is held.
  function observe(model) {
    pendingObserved = model;
    if (observedFrame) return;
    observedFrame = requestAnimationFrame(() => {
      observedFrame = 0;
      const latest = pendingObserved; pendingObserved = null;
      applyObserved(latest);
    });
  }

  function syncObserved(svg) {
    if (!svg || !map || map.svg !== svg) return;
    const present = new Set();
    for (const point of outsideDriver() ? observedPoints() : []) {
      const id = Number(point.id);
      present.add(id);
      let mark = map.observed.get(id);
      if (!mark) {
        const style = `--point-colour:${pointColour(id)}`;
        const ring = el("circle", {class: "point-radius observed", style, "data-observed-radius": id}, map.fields);
        const node = el("g", {class: "spatial-point observed", style, "data-observed-id": id}, map.handles);
        const handle = px(node);
        handle.setAttribute("transform", `scale(${1 / camera.scale})`);
        el("circle", {r: 12, class: "point-handle"}, handle);
        el("text", {x: 0, y: 3.5, class: "point-label"}, handle).textContent = `P${id}`;
        mark = {node, ring}; map.observed.set(id, mark);
      }
      const signature = `${point.x},${point.y},${point.r}`;
      if (mark.signature !== signature) {
        mark.node.setAttribute("transform", `translate(${point.x} ${point.y})`);
        mark.ring.setAttribute("cx", point.x); mark.ring.setAttribute("cy", point.y); mark.ring.setAttribute("r", point.r);
        mark.signature = signature;
      }
    }
    for (const [id, mark] of map.observed) if (!present.has(id)) {
      mark.node.remove(); mark.ring.remove(); map.observed.delete(id);
    }
  }

  function applyObserved(model) {
    const driver = value => JSON.stringify([value?.driver?.source, value?.driver?.sender]);
    const before = driver(observed);
    observed = model;
    if (!last) return;
    if (driver(observed) !== before) render(...last);
    // A driver switch can also arrive during a drag, when render is guarded.
    syncObserved(document.getElementById("spatial"));
    renderDriver();
  }

  function toggleSecondElement(seat, ws, W) {
    if (!Array.isArray(seat.positions?.[0])) return;
    const positions = clone(seat.positions);
    if (positions.length > 2) return;
    if (positions.length === 2) positions.splice(1, 1);
    else positions.push([Math.min(round(positions[0][0] + 0.8), W), positions[0][1]]);
    ws.send("update_seat", {id:seat.id, positions}); seat.positions = positions;
    render(...last);
  }

  function renderEditor(editor, ws) {
    editorLast = [editor, ws];
    const panel = document.getElementById("editor-preview");
    const svg = document.getElementById("editor-spatial");
    if (!panel || !svg) return;
    panel.hidden = !editor.active;
    if (!editor.active || editorPointDrag) return;
    const authored = editor.points || (editor.points = {});
    if (selectedEditorPoint !== null && !authored[selectedEditorPoint] && !authored[String(selectedEditorPoint)]) {
      selectedEditorPoint = null;
    }
    const W = 5, D = 4, P = 0.55;
    svg.setAttribute("viewBox", `${-W-P} ${-D-P} ${2*(W+P)} ${2*(D+P)}`);
    svg.replaceChildren();
    const defs = el("defs", {}, svg);
    const clip = el("clipPath", {id: "editor-room-clip"}, defs);
    el("rect", {x: -W, y: -D, width: 2*W, height: 2*D}, clip);
    el("rect", {x: -W, y: -D, width: 2*W, height: 2*D, class: "editor-room"}, svg);
    const fields = el("g", {"clip-path": "url(#editor-room-clip)"}, svg);
    for (const point of Object.values(authored)) {
      el("circle", {cx: point.x, cy: point.y, r: point.r,
                    class: "editor-point-radius", "data-editor-radius-id": point.id,
                    style: `--point-colour:${pointColour(point.id)}`}, fields);
    }
    const origin = el("g", {class: "editor-origin", "data-editor-origin": "true"}, svg);
    el("line", {x1: -.48, y1: 0, x2: .48, y2: 0}, origin);
    el("line", {x1: 0, y1: -.48, x2: 0, y2: .48}, origin);
    el("circle", {r: .28}, origin);
    el("text", {x: 0, y: .07}, origin).textContent = "E";
    const handles = el("g", {"clip-path": "url(#editor-room-clip)"}, svg);
    for (const point of Object.values(authored)) {
      const group = el("g", {class: "editor-spatial-point",
        "data-editor-point-id": point.id, transform: `translate(${point.x} ${point.y})`,
        style: `--point-colour:${pointColour(point.id)}`}, handles);
      el("circle", {r: .25, class: "editor-point-handle"}, group);
      el("text", {x: 0, y: .07, class: "editor-point-label"}, group).textContent = `P${point.id}`;
    }
    renderEditorPointList(authored);
    bindEditorPointControls(authored, ws);
    svg.onpointerdown = event => {
      const group = event.target.closest("g[data-editor-point-id]");
      if (!group) return;
      selectedEditorPoint = Number(group.dataset.editorPointId);
      editorPointDrag = {id: selectedEditorPoint, group};
      svg.setPointerCapture(event.pointerId);
      event.preventDefault();
    };
    svg.onpointermove = event => {
      if (!editorPointDrag) return;
      let [x, y] = toSvg(svg, event);
      x = Math.min(Math.max(x, -W), W); y = Math.min(Math.max(y, -D), D);
      editorPointDrag.at = [round(x), round(y)];
      editorPointDrag.group.setAttribute("transform", `translate(${x} ${y})`);
      const ring = svg.querySelector(`[data-editor-radius-id="${editorPointDrag.id}"]`);
      if (ring) { ring.setAttribute("cx", x); ring.setAttribute("cy", y); }
      sendEditorPoint(editorPointDrag.id, x, y, false);
    };
    svg.onpointerup = () => {
      if (!editorPointDrag) return;
      if (editorPointDrag.at) sendEditorPoint(editorPointDrag.id, ...editorPointDrag.at, true);
      editorPointDrag = null;
      renderEditor(...editorLast);
    };
    svg.onpointercancel = svg.onlostpointercapture = () => {
      if (!editorPointDrag) return;
      editorPointDrag = null;
      renderEditor(...editorLast);
    };
  }

  function editorPoint(authored, id) {
    return authored[id] || authored[String(id)];
  }

  function sendEditorPoint(id, x, y, final) {
    if (!editorLast) return;
    const [editor, ws] = editorLast;
    const point = editorPoint(editor.points || {}, id);
    if (!point) return;
    point.x = round(x); point.y = round(y);
    const now = performance.now();
    if (final || now - lastEditorPointSend >= 40) {
      lastEditorPointSend = now;
      ws.send("set_editor_point", {point: clone(point)});
    }
  }

  function renderEditorPointList(authored) {
    const list = document.getElementById("editor-point-list");
    list.innerHTML = Object.values(authored).sort((a,b)=>Number(a.id)-Number(b.id)).map(point =>
      `<button class="point-list-button${Number(point.id)===selectedEditorPoint?' selected':''}" data-editor-point-select="${Number(point.id)}" style="--point-colour:${pointColour(point.id)}"><i></i>Point ${Number(point.id)}</button>`).join("");
    list.querySelectorAll("[data-editor-point-select]").forEach(button => button.onclick = () => {
      selectedEditorPoint = Number(button.dataset.editorPointSelect);
      renderEditor(...editorLast);
    });
  }

  function bindEditorPointControls(authored, ws) {
    const controls = document.getElementById("editor-point-controls");
    const editor = editorLast?.[0] || {};
    document.querySelectorAll('input[name="editor-point-element"]').forEach(input => {
      input.checked = Number(input.value) === Number(editor.point_element || 0);
      input.onchange = () => {
        if (!input.checked) return;
        editor.point_element = Number(input.value);
        ws.send("set_editor_point_element", {element: editor.point_element});
      };
    });
    const active = editorPoint(authored, selectedEditorPoint);
    controls.hidden = !active;
    document.getElementById("editor-point-add").onclick = () => {
      const used = new Set(Object.keys(authored).map(Number));
      let id = 0; while (used.has(id)) id++;
      const point = {id, x: -2, y: 0, r: 3, falloff: 1};
      authored[id] = point; selectedEditorPoint = id;
      ws.send("set_editor_point", {point: clone(point)});
      renderEditor(...editorLast);
    };
    if (!active) return;
    document.getElementById("editor-point-title").textContent = `Point ${active.id}`;
    if (!controls.contains(document.activeElement)) {
      document.getElementById("editor-point-radius").value = active.r;
      document.getElementById("editor-point-falloff").value = active.falloff;
    }
    const sendEdit = () => {
      active.r = Number(document.getElementById("editor-point-radius").value);
      active.falloff = Number(document.getElementById("editor-point-falloff").value);
      ws.send("set_editor_point", {point: clone(active)});
      renderEditor(...editorLast);
    };
    document.getElementById("editor-point-radius").onchange = sendEdit;
    document.getElementById("editor-point-falloff").onchange = sendEdit;
    document.getElementById("editor-point-delete").onclick = () => {
      const id = Number(active.id);
      delete authored[id]; delete authored[String(id)]; selectedEditorPoint = null;
      ws.send("clear_editor_point", {id}); renderEditor(...editorLast);
    };
  }

  // `camera` is the state object 4-zoom-pan moves: set its scale and offset, then
  // call `layout()` to redraw markers and labels for it.
  const layout = () => { const svg = document.getElementById("spatial"); if (svg) layoutMap(svg); };
  window.Spatial = {render, renderEditor, frame, observe, deviceName, camera, layout, seatNodes,
    setHover, selectionChanged, showOnMap, scrollWithin,
    get hoveredSeat() { return hoveredSeat; },
    get deviceNames() { return deviceNames; }, set deviceNames(value) { setDeviceNames(value); },
    get dragging() { return panDrag !== null || pinchDrag !== null || seatDrag !== null || pointDrag !== null || listenerDrag !== null || headingDrag !== null || rangeDrag !== null || editorPointDrag !== null; }};
})();
