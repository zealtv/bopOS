# Getting started

The shortest path to a working bopOS system: a simulated five-node fleet and
the real dashboard, on one laptop, in about ten minutes. No Raspberry Pi, no
audio hardware, nothing to solder.

## What you need

- a laptop with **Python 3.11+** and **Git**
- any modern browser

That's it for the simulated tour. Real sound and real hardware come later,
each with its own guide.

## 1. Clone and set up

```sh
git clone --recursive https://github.com/zealtv/bopOS.git
cd bopOS

python3 -m venv ~/.venvs/bopos
~/.venvs/bopos/bin/pip install -r dashboard/requirements.txt
```

Or just run `./install-dashboard.sh` from the repo root, which does the two lines above
for you. Then `./run.sh` starts the dashboard (it stands in for the
`server.py` command in step 2 — add a simulated fleet in a second terminal as
below).

`install-dashboard.sh` also makes your **workspace**, `workspace/` inside the
bopOS folder: the place for your projects, patches and assets, with the two demo
patches already in `patches/`. It prints where it is, and **Settings →
Workspace → Open in Finder** opens it. See
[the dashboard's Workspace section](../dashboard/README.md#workspace).

## 2. Start the dashboard and a simulated fleet

Two terminals, both from the repo root.

Terminal 1 — the dashboard:

```sh
~/.venvs/bopos/bin/python dashboard/server.py
```

Terminal 2 — five fake nodes speaking the real protocol:

```sh
~/.venvs/bopos/bin/python tools/simfleet.py --devices 5
```

Open <http://localhost:5580/>. Within a couple of seconds the header shows
**5 / 5 online** — the simulated nodes were discovered from their heartbeats,
exactly the way real Pis are.

## 3. Look around

The application is eight tabs. Left to right, roughly "perform → place →
maintain":

![Control tab: per-Seat live controls](images/tab-dashboard.png)

**Control** is the live-performance surface: every parameter
declared by the active patch, in cards targeting All, a group or a Seat.
The master fader and **MUTE ALL** stay visible in the header on every tab.
Event lead time is in the **Event lead** section of the **Settings** tab. The
**Remote** link opens a standalone tablet view; only parameters marked
`"dashboard": true` appear there. The old `#dashboard` link still opens Control.

![Seats tab: the room map with numbered elements and the seat roster](images/tab-seats.png)

**Seats** is where the piece meets the room: a scaled floor plan where each
Seat's speaker elements are dragged into position, moving points are
authored, and groups are managed. Markers keep a readable screen size in large
rooms. Scroll to zoom, drag empty floor to pan, or use **+**, **−** and **Fit**.
Unplaced Seats sit in the strip below the map; drag a chip onto the floor to
place it, or drag a marker back to the strip to unplace it.

Tab enters the map at the selected Seat. Arrow keys focus the nearest Seat in
that direction and bring it into view; Enter or Space selects it. The listener
keeps its own arrow keys for heading and range. The Seat list and workspace
scroll inside the tab, keeping the map in view.

The map draws the points the fleet currently holds, and a line above the point
controls names who drives them: Seats, a Show step, or an outside app (with its
address, since when, and how many points). Points from elsewhere show as hollow
cyan rings and can't be dragged. While something else drives, **Seats points
paused** shows and Add point, the point list and the point editor stop
responding; the dashboard sends no point motion, edit or clear of its own. Once
an outside app has been quiet for two seconds (at once after a Show step),
**Take over** sends one full frame of the Seats points and makes Seats the
driver again.

![Devices tab: physical device roster with per-device actions](images/tab-devices.png)

**Devices** is the hardware roster: every physical box that has ever
heartbeated, its binding to a Seat, signal strength, per-device mute, and
maintenance actions (identify, reboot, update). Unassigned devices — like
the fifth simulated node here — wait in this list until bound to a Seat.

![Patches tab: fleet patch deployment and the manifest editor](images/tab-patches.png)

**Patches** manages what the fleet plays: pick one of the project's patches,
**Set Live** to converge every node to it, make a **New Version** to try
changes while the fleet keeps playing, and edit patch manifests — parameters,
cues, capabilities — right in the browser.

**Assets** delivers big media (sample packs, textures) to every device or to
one, a few at a time, and shows exactly what each box has installed. **Show** is the
performance-control surface: author steps of OSC messages with durations
and follow actions, play them against the fleet, and watch the outgoing
and incoming OSC consoles. **OSC** lists the addresses the dashboard's own
input port accepts, generated from the active patch. **Settings** holds facts
about the dashboard host itself: its release, build state, git hash, the OSC
contract version it speaks and the project storage schema. It is read-only
for now.

The **Monitor** captures raw traffic only in visible, unpaused console panes.
Sync, heartbeats and points appear as rates by default; **Capture filters**
opts into their raw lines and selects address prefixes or device UIDs. The
separate search filters retained lines. Pause suspends capture; resuming has
no backlog. See [Monitor capture and transport](MONITOR-TRANSPORT.md) for
history, loss indicators, bounds and the internal subscription API.

## 4. Try the loop

A two-minute exercise to feel the system move:

1. In **Devices**, find the unassigned node and bind it to a new Seat.
2. In **Seats**, drag its element somewhere on the map.
3. In **Seats**, press **Add point** and drag the point near that element —
   the simulated node computes its proximity value just like a real one.
4. Pull the header master fader down and back up.
5. Press **MUTE ALL**, then release it. Safe, idempotent, and instant — this
   is the one control the framework owns end-to-end. While muted, a red
   **MUTED — UNMUTE** button stays visible in the header.

Everything you just did used the real wire protocol; only the audio was
missing.

## Where next

- **Hear it** — `tools/audition.py` runs real engine instances on your
  laptop, spatially mixed, against the same dashboard
  ([dashboard/README.md](../dashboard/README.md) has the recipe). Requires
  Pure Data installed locally; macOS is the well-trodden platform.
- **Write your own patch** — [COMPOSING.md](COMPOSING.md), the composer
  guide. Copy a demo, edit, deploy; no Git required.
- **Build a real node** — [INSTALL.md](INSTALL.md): flashing a Pi, the
  venue network recipe, and first boot.
- **Understand the machinery** — [ARCHITECTURE.md](ARCHITECTURE.md), a
  ten-minute tour of how it all fits together.
