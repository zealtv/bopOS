// The Seats map's camera arithmetic, kept pure so Node can test it
// (tests/test_spatial_camera.py). No DOM, no state: every function takes what it
// needs and returns a value.
//
// A camera is {scale, offset}: `scale` is CSS pixels per metre and `offset` is the
// room point [x, y], in metres, at the top-left corner of the map's box. The
// SVG viewBox is the box expressed in metres, so it always has the box's own
// aspect and nothing letterboxes. Markers are drawn in pixels inside a group
// scaled by 1 / scale (metres per pixel), so they keep one screen size at any zoom.
(function (root) {
  const FIT_MARGIN = 30;            // px kept clear around the room at fit
  const SCALE_FLOOR = 0.5;          // px per metre; keeps a degenerate box drawable
  const MARKER_MIN = 8, MARKER_MAX = 26;   // px across
  const SELECTED_MIN = 24;          // the selected Seat draws at least this big
  const ID_MIN = 18, ID_MIN_WIDE = 22;     // marker size that can hold an ID (three digits)
  const LABELS_FROM = 44;           // px between neighbours before labels draw
  const LABEL_HEIGHT = 14, LABEL_GAP = 1, LABEL_CHAR = 7, LABEL_SIDE = 6;

  const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

  // Fit the whole room into a box of boxW x boxH px with `margin` px clear on
  // every side, centred.
  function fit(boxW, boxH, roomW, roomD, margin = FIT_MARGIN) {
    const w = Math.max(Number(boxW) || 0, 1), h = Math.max(Number(boxH) || 0, 1);
    const scale = Math.max(Math.min((w - 2 * margin) / roomW, (h - 2 * margin) / roomD), SCALE_FLOOR);
    return {scale, offset: [roomW / 2 - w / scale / 2, roomD / 2 - h / scale / 2]};
  }

  // The viewBox [x, y, width, height], in metres, of a box under a camera.
  function viewBox(camera, boxW, boxH) {
    return [camera.offset[0], camera.offset[1], boxW / camera.scale, boxH / camera.scale];
  }

  const toScreen = (camera, x, y) =>
    [(x - camera.offset[0]) * camera.scale, (y - camera.offset[1]) * camera.scale];
  const toRoom = (camera, px, py) =>
    [camera.offset[0] + px / camera.scale, camera.offset[1] + py / camera.scale];

  // The view keeps a 30 px margin at its limits. An axis on which the whole
  // room fits stays centred; otherwise neither wall can pass the far edge.
  function limits(boxW, boxH, roomW, roomD) {
    const min = fit(boxW, boxH, roomW, roomD).scale;
    return {min, max: Math.max(120, min * 3)};
  }
  function constrain(camera, boxW, boxH, roomW, roomD) {
    const {min, max} = limits(boxW, boxH, roomW, roomD);
    const scale = clamp(camera.scale, min, max), margin = FIT_MARGIN / scale;
    const offset = [roomW, roomD].map((room, axis) => {
      const view = [boxW, boxH][axis] / scale;
      return view >= room ? (room - view) / 2 : clamp(camera.offset[axis], -margin, room - view + margin);
    });
    return {scale, offset};
  }
  function zoomAt(camera, px, py, factor, boxW, boxH, roomW, roomD) {
    const {min, max} = limits(boxW, boxH, roomW, roomD);
    const scale = clamp(camera.scale * factor, min, max);
    const anchor = toRoom(camera, px, py);
    return constrain({scale, offset: [anchor[0] - px / scale, anchor[1] - py / scale]},
      boxW, boxH, roomW, roomD);
  }
  // dx, dy are pointer travel in screen pixels (the floor follows the hand).
  function pan(camera, dx, dy, boxW, boxH, roomW, roomD) {
    return constrain({scale: camera.scale,
      offset: [camera.offset[0] - dx / camera.scale, camera.offset[1] - dy / camera.scale]},
      boxW, boxH, roomW, roomD);
  }

  // For each element, the distance in metres to the nearest element of a
  // *different* Seat (Infinity when there is none), in the order given. A
  // two-element Seat is never its own neighbour. `elements` is [{id, x, y}].
  function nearestDistances(elements) {
    const order = elements.map((e, index) => index)
      .sort((a, b) => elements[a].x - elements[b].x || elements[a].y - elements[b].y || a - b);
    const out = new Array(elements.length).fill(Infinity);
    const gap = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    for (let i = 0; i < order.length; i++) {
      const here = elements[order[i]];
      let best = Infinity;
      // Sweep outwards in x order and stop once the x gap alone passes the best.
      for (let j = i - 1; j >= 0 && here.x - elements[order[j]].x < best; j--) {
        const other = elements[order[j]];
        if (other.id !== here.id) best = Math.min(best, gap(here, other));
      }
      for (let j = i + 1; j < order.length && elements[order[j]].x - here.x < best; j++) {
        const other = elements[order[j]];
        if (other.id !== here.id) best = Math.min(best, gap(here, other));
      }
      out[order[i]] = best;
    }
    return out;
  }

  // How far apart Seats typically sit: the lower quartile of those nearest
  // distances. With fewer than two Seats there is no neighbour, so a quarter of
  // the room's long side.
  function spacing(elements, roomW, roomD) {
    const fallback = Math.max(roomW, roomD) / 4;
    if (new Set(elements.map(e => e.id)).size < 2) return Math.max(fallback, 0.3);
    const nearest = nearestDistances(elements).filter(Number.isFinite).sort((a, b) => a - b);
    return Math.max(nearest[Math.floor(nearest.length / 4)], 0.3);
  }

  // A marker's diameter in px: 0.8 x the typical neighbour distance as drawn,
  // held between 8 and 26.
  const markerSize = (gap, scale) => clamp(0.8 * gap * scale, MARKER_MIN, MARKER_MAX);

  // The lower quartile sets one size for the room, so a single close pair can't
  // shrink every marker. But a Seat whose nearest neighbour draws closer than
  // that size gives way to it: 0.92 of the distance, never under 8 px, so the
  // markers of two Seats don't overlap.
  const fitSize = (size, nearest, scale) => Math.max(MARKER_MIN, Math.min(size, 0.92 * nearest * scale));

  // The size a Seat draws at: the selected Seat never draws below 24 px.
  const shownSize = (size, big) => big ? Math.max(size, SELECTED_MIN) : size;

  // dots < ids < labels. An ID needs 18 px of marker (22 px when an ID has
  // three digits); labels need neighbours 44 px apart.
  function level(gap, scale, size, wide) {
    if (gap * scale >= LABELS_FROM) return "labels";
    return size >= (wide ? ID_MIN_WIDE : ID_MIN) ? "ids" : "dots";
  }

  // The screen box of a label under a marker centred at (x, y), `size` across,
  // `lines` tall (a hovered Seat's label has a second line); `text` is its
  // longest line. The width is an estimate that errs wide, so a placed label
  // never touches its neighbour.
  function labelBox(x, y, size, text, lines = 1) {
    const w = String(text).length * LABEL_CHAR + LABEL_SIDE;
    return {x: x - w / 2, y: y + size / 2 + LABEL_GAP, w, h: LABEL_HEIGHT * lines};
  }

  const touches = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;

  // Which labels to draw. `markers` is every marker on screen as {id, x, y, size}
  // (screen px, centre); `labels` is the candidates as {id, x, y, size, text, big}.
  // A label draws only if its box misses every marker but its own and every label
  // already placed. Big labels (selected, hovered) go first and always draw, then
  // ascending ID, so the result is stable while the map pans. Returns the shown IDs.
  function placeLabels(markers, labels) {
    const boxes = markers.map(m => ({id: m.id, x: m.x - m.size / 2, y: m.y - m.size / 2, w: m.size, h: m.size}));
    const placed = [];
    const shown = [];
    const order = labels.slice().sort((a, b) => (b.big ? 1 : 0) - (a.big ? 1 : 0) || a.id - b.id);
    for (const label of order) {
      const box = labelBox(label.x, label.y, label.size, label.text, label.lines || 1);
      const blocked = boxes.some(other => other.id !== label.id && touches(box, other))
        || placed.some(other => touches(box, other));
      if (label.big || !blocked) { placed.push(box); shown.push(label.id); }
    }
    return shown;
  }

  // The Seats tab's page layout: one pure function of the tab's box and the room's
  // aspect (width / depth). `width` x `height` is the tab's content box in px;
  // `chrome` is the measured height of the strip across the top (`strip`) and of
  // what sits under the map inside its card (`foot`: tray, group legend).
  // Side by side unless stacking would draw the room at least a quarter bigger,
  // or the tab is under 780 px wide. The map column takes the width the room needs
  // at full height; the sidebar takes the rest, between SIDE_MIN and SIDE_MAX.
  // Once the operator has dragged the divider, `chrome.frac` (the map column's share of
  // the tab's width) replaces that default: the tab takes its full width, the map column
  // takes frac of it, clamped so the sidebar keeps SIDE_MIN and the map MAP_DRAG_MIN, and
  // only a narrow tab stacks. Returns {mode, tabW, mapW, sideW, stageH, mapMin, mapMax}:
  // `stageH` is the map's height when stacked; side by side the map fills its card.
  const GAP = 16, SIDE_MIN = 380, SIDE_MAX = 820, MAP_MIN = 340, MAP_DRAG_MIN = 320, CARD_PAD = 30, STACK_BELOW = 780;
  function layoutFor(width, height, aspect, chrome = {}) {
    const strip = Number(chrome.strip) || 0, foot = Number(chrome.foot) || 0;
    const ratio = aspect > 0 && isFinite(aspect) ? aspect : 1;
    const availW = Math.max(Number(width) || 0, 1), availH = Math.max(Number(height) || 0, 1);
    const stageSide = Math.max(160, availH - (strip + 12 + foot + 8 + CARD_PAD));
    const ideal = Math.max(MAP_MIN, Math.ceil((stageSide - 2 * FIT_MARGIN) * ratio + 2 * FIT_MARGIN + CARD_PAD));
    const frac = Number(chrome.frac);
    const dragged = frac > 0 && isFinite(frac);
    const mapMin = MAP_DRAG_MIN, mapMax = Math.max(mapMin, availW - GAP - SIDE_MIN);
    const tabW = dragged ? availW : Math.min(availW, ideal + GAP + SIDE_MAX);
    const sideW = dragged ? availW - GAP - clamp(Math.round(frac * availW), mapMin, mapMax)
      : clamp(tabW - GAP - ideal, SIDE_MIN, SIDE_MAX);
    const mapW = tabW - GAP - sideW;
    const drawn = (w, h) => Math.min((w - 2 * FIT_MARGIN) / ratio, h - 2 * FIT_MARGIN);   // room depth, px
    const stageH = Math.round(clamp((availW - CARD_PAD - 2 * FIT_MARGIN) / ratio + 2 * FIT_MARGIN, 200, availH * 0.58));
    const stack = availW < STACK_BELOW || (!dragged && mapW < MAP_MIN)
      || (!dragged && drawn(availW - CARD_PAD, stageH) > 1.25 * drawn(mapW - CARD_PAD, stageSide));
    return {mode: stack ? "stack" : "side", tabW: Math.floor(tabW), mapW: Math.floor(mapW),
      sideW: Math.floor(sideW), stageH, mapMin, mapMax: Math.floor(mapMax)};
  }

  // Arrow navigation searches a forward cone from each element of the
  // focused Seat, favouring a straight move as well as a short one. Ascending
  // ID breaks ties; a nearly sideways neighbour cannot capture an arrow.
  // With no candidate (or no current Seat), keep the current ID.
  function nearestInDirection(elements, current, key) {
    const direction = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[key];
    if (!direction) return current;
    const origins = elements.filter(item => item.id === current);
    let best = current, distance = Infinity;
    for (const origin of origins) for (const item of elements) {
      if (item.id === current) continue;
      const dx = item.x - origin.x, dy = item.y - origin.y;
      const along = dx * direction[0] + dy * direction[1];
      const across = Math.abs(dx * direction[1] - dy * direction[0]);
      if (along <= 0 || across > along * 1.5) continue;
      const gap = along + across * 2;
      if (gap < distance || (gap === distance && item.id < best)) { best = item.id; distance = gap; }
    }
    return best;
  }

  const api = {FIT_MARGIN, MARKER_MIN, MARKER_MAX, SELECTED_MIN, fit, viewBox, toScreen, toRoom, limits, constrain, zoomAt, pan,
    nearestDistances, spacing, markerSize, fitSize, shownSize, level, labelBox, placeLabels, layoutFor, nearestInDirection};
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SpatialCamera = api;
})(typeof window !== "undefined" ? window : globalThis);
