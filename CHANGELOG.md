# Changelog

One entry per release, newest first. Each entry names the compatibility facts
for that release: the OSC contract version, the provision level and the
project storage schema. Releases with the same major number interoperate in
one fleet, dashboard first (update the dashboard before or with the devices),
subject to the compatibility exceptions recorded below. See
[docs/releasing.md](docs/releasing.md) for the cycle.

## v1.4.0 (2026-12-20): contract 1.29 · provision level 2 · schema 1

- **The dashboard can serve time.** A new Settings → Time server section
  lets the dashboard answer NTP requests with its host's time, so devices
  running an NTP client such as chrony can keep their clocks with the
  dashboard's on a network with no internet. **Off by default:** until an
  operator turns it on, nothing listens and nothing changes. It uses UDP
  123 unless Settings names another port, and says so in the section if
  that port can't be used. The choice is kept per host, not per workspace.
- **Smooth clock** (on by default, and only in effect while serving): the
  time served comes from a clock of the dashboard's own that eases toward
  the host's clock by at most 500 ppm instead of jumping when the host's
  clock is corrected, and starts at the host's time whenever serving is
  turned on. Settings shows how far it is from the host's clock. With it
  off, the host's clock is served unchanged.
- **OSC contract 1.29** adds the time service (§4.4) and its port. No OSC
  message, device or engine changes; devices need no update.

## v1.3.4 (2026-12-20): contract 1.28 · provision level 2 · schema 1

- **The public test run passes again.** Two tests failed in the public
  repository's continuous integration since 6 December: one used Python
  3.12 string syntax that the CI's Python 3.11 can't read, and one expected
  a number to overflow a value box at a width that depends on the fonts
  installed. Both are fixed; no change to the dashboard or the devices.

No change to the devices, the OSC contract or file formats.

## v1.3.3 (2026-12-20): contract 1.28 · provision level 2 · schema 1

- **The installer makes the workspace.** `./install-dashboard.sh` now
  creates the dashboard's workspace (`projects`, `patches` with `demo-pd`
  and `demo-sc`, `assets`, `host`) and says where it is, instead of leaving
  it to the dashboard's first start.
- **The Assets tab keeps its scroll position.** With a fleet online, the
  page no longer jumps back to the device picker or the last-clicked button
  on each heartbeat.
- **Seats keep their focus and their names.** The Seats list, Device roster
  and Seat panel keep keyboard focus across the dashboard's redraws, and a
  seat name typed in the list is stored whole (it was being cut to its first
  letter).
- **Large patch manifests reach the editor.** The editor's audition sends a
  patch's `bopos.patch.json` compacted, so a manifest that's too big for one
  datagram on macOS when indented (`net.inet.udp.maxdgram`, 9,216 bytes by
  default) still fits. A message that won't fit now says how big it is and
  what limit it hit, instead of `Message too long`. Saved manifests keep
  their indentation.
- **Version numbers.** [docs/releasing.md](docs/releasing.md) now sets out
  how versions are chosen: dashboard first, new features ship off, a changed
  default is a major unless existing installations keep the old behaviour,
  and changes that touch a device's operating system are flagged and checked
  on hardware.
- No change to the devices, the OSC contract or file formats.

## v1.3.2 (2026-12-18): contract 1.28 · provision level 2 · schema 1

- **bopOS now has a licence.** bopOS is released under the bopOS Licence 1.0
  in [LICENSE.md](LICENSE.md), a source-available licence. It is free for
  small projects (project income of A$20,000 or less), testing, teaching and
  personal use; other uses need a season licence at the rates in
  [licensing/RATES.md](licensing/RATES.md). The README has a Licence section
  that points to both.
- No change to the devices, the OSC contract or file formats.

## v1.3.1 (2026-12-17): contract 1.28 · provision level 2 · schema 1

- **Open the workspace from Settings.** Settings → Workspace has an **Open in
  Finder** button that shows the workspace in the host's file browser
  (Finder on macOS, the desktop's file manager on Linux through `xdg-open`).
  It appears only on a page opened on the host itself, since the window opens
  on the host's screen; the dashboard refuses the request from any other
  device.
- **The bopOS folder's `assets/` and `patches/` say where your files go.**
  Both READMEs now open with a direction not to put anything there on the
  dashboard computer, and point to the workspace's `assets/` and `patches/`
  instead. On a device, those folders still hold what the dashboard sends.
- No change to the devices, the OSC contract or file formats.

## v1.3.0 (2026-12-16): contract 1.28 · provision level 2 · schema 1

- **The workspace.** The dashboard host keeps its working files in one
  folder: `projects/`, `patches/`, `assets/` and `host/` (device registry,
  current project, performance mode, saved Wi-Fi passphrases). By default it
  is `workspace/` inside the bopOS folder, which Git ignores and releases
  never include; `--workspace` names another for one run, and each folder's
  own flag still wins. The first start copies `demo-pd` and `demo-sc` in;
  the tracked demos stay the source, and New patch reads the template from
  the bopOS folder. Settings shows the workspace read-only, with its folders,
  counts and sizes.
- **Patches find bopOS from the workspace.** The workspace holds a `pd` link
  to the framework's `pd/` folder, made or repaired at every start, so a
  patch's `-path ../../pd` declares work unchanged there, also when it is
  opened by hand in Pure Data. Simulation and the patch editor now pass Pd
  the `pd`, `pd/bop` and `pd/bop/babs` folders as well, so they work without
  the link. Settings shows whether the link is in place.
- **Moving an existing install.** An install with its projects, patches,
  slots or `dashboard/devices.json` in the old places keeps using them until
  they move: start-up prints the `mkdir` and `mv` lines to run with the
  dashboard stopped. Nothing moves by itself.
- **Push targets fold away.** In the Patches tab, the Push targets list is
  always a fold, so a long list can be put away above the manifest editor.
  Its summary counts the devices and each push state; it opens by itself
  when the devices differ.
- No change to the devices or the OSC contract.

## v1.2.0 (2026-12-16): contract 1.28 · provision level 2 · schema 1

- **Faster asset updates.** Before fetching, a device no longer re-reads
  every file it already holds: a file unchanged on disk since the device last
  verified it counts as current by its stored hash, so re-sending a slot with
  a few changed files spends seconds checking instead of minutes. Downloaded
  files are still hash-verified. Each finished row in the send queue shows how
  long the device spent receiving and how long checking. Device change; the
  OSC contract gains an editorial note only (1.28 am.).

- **Projects at the top level.** Projects live in `projects/` beside
  `patches/` by default, new `--projects-dir` sets another folder, and a
  project can hold a `files` folder of working files that the dashboard
  ignores. An install that has only `dashboard/projects/` keeps using it and
  logs how to move it; an explicit `--data-dir` alone keeps projects
  under it. The device registry and current-project file stay in `dashboard/`.
  No change to the devices or the OSC contract.

- **Assets: send to All.** The Assets tab's device picker has an **All** chip.
  A send to All (or to one device) joins a queue shown above the catalog:
  each device's row shows its state and how many megabytes it has received (an
  exact percentage when the slot was absent), a device that already holds the
  current slot is skipped, a device that goes quiet for two minutes fails and
  offers **Retry**, and **Cancel remaining** drops the devices still waiting.
  The dashboard sends to one device at a time by default; **Devices at once**
  allows up to four. The queue doesn't survive a dashboard restart. The
  dashboard now also asks once, before queuing, when the running patch
  declares the slot. No change to the devices or the OSC contract.

- **Patch and asset pushes.** The dashboard sends each device its fetch
  request at the device's own address instead of broadcasting it, and resends
  it (after 3, 6, 12, 24 and 48 s) until the device acknowledges, so one lost
  message no longer leaves a device "unanswered" until someone pushes again.
  No change to the devices or the OSC contract.

## v1.1.0 (2026-12-09): contract 1.28 · provision level 2 · schema 1

- **OSCQuery.** The dashboard describes the outside input over HTTP on TCP
  5552, beside the UDP input of the same number: a read-only tree of the
  addresses it accepts (`all`, each group by name, each Seat by number, with
  the active patch's parameters and events, and the current value where one is
  known), so an OSCQuery client can import them. `--oscquery-port` moves it;
  if the port can't be bound the dashboard says so in a notice and carries on.
  Open TCP 5552 on the dashboard machine's firewall. OSC contract 1.28. A
  parameter or event in `bopos.patch.json` may carry an optional one-line
  `description`, which the tree shows. `pt` and `point` can no longer be group
  names; a group that has one is renamed on load, with the usual notice. The OSC
  tab lists `/point` (devices still receive `/pt`) and shows the OSCQuery
  address. Published controls use `/<target>/<identity>`, with parameters and
  events together in manifest tree order. Manifests refuse identities shared
  across the two planes or starting with `os`, `io`, `sync`, `e` or `p`.
  Each method and overload names its arguments (`ARGUMENT_NAMES`, an extension
  qtable reads; an event's names are its field names).
  The dashboard advertises the tree over mDNS as `bopOS` (`_oscjson._tcp`),
  renaming on a name clash; a failure is a notice and the HTTP address still
  works. `--no-oscquery-mdns` disables advertising for isolated tests.
  Nodes on this release refuse a manifest with a cross-plane identity or a
  reserved first segment (`os`, `io`, `sync`, `e`, `p`); v1.0.0 nodes accept
  the same manifest. Device wire forms do not change.
- **Patch manifests.** Parameters and events share one ordered `controls`
  list; events carry `kind: "event"`. Legacy `params` and `events` arrays
  still load. Changed saves use the new form; unchanged saves preserve the
  original bytes. OSC addresses and parameter-schema identities are unchanged.
  **The `controls` form needs v1.1.0 nodes.** A v1.0.0 node silently reads it
  as no declared parameters: `/p/*` passes through raw, without fades, loops,
  LFOs or stored static values for engine-ready replay. Update every device
  before saving patches in the editor or pushing a `controls` manifest.
  Legacy two-array manifests still work on both releases.

- **Outside control.** The Monitor shows traffic arriving on the input port
  (5552) as a source of its own, beside the devices' traffic. The Seats tab
  draws the points moving, whoever moves them (its own test points, a Show
  step or an outside app), names which of them is driving, and can take the
  points back. The Show tab's point builder names the `/pt` fields as the
  contract does (id, x, y, radius, falloff).
- **Addresses.** The manifest editor, the Control cards and the OSC tab show a
  patch's parameters and events as one address tree, in manifest order. The
  manifest editor edits descriptions beside each declaration, and the OSC tab
  lists every address the input accepts with its arguments, `/point`
  included.
- **Seats map.** The Seats tab's map works for large rooms of any shape. Seats
  are drawn at screen size and the map zooms (wheel, pinch, `+`, `−`, `Fit`,
  keys) and pans within the room. Unplaced Seats wait in a strip of chips
  above the map. The tab fills the window, and a divider between the map and
  the Seat list drags to resize (double-click restores it). Hovering or
  selecting a Seat in the list or on the map shows it in the other, and Open
  Seat from the Devices tab shows it on the map. A hovered Seat names the
  device on it, a remembered device included, or says it is unassigned.
  Clicking empty floor places the selected unplaced Seat; it no longer
  creates a Seat.
- **Patch pushes.** A device that doesn't answer a patch fetch shows as
  unanswered, and Update patch retries it. A patch switch waits for fresh
  evidence from the device before it reports success or failure.
- **Simulation.** Leaving Simulation stops every engine it started.
- **Dashboard.** Master and MUTE ALL stay visible on every tab, including
  narrow screens. Theme selection and event lead time move to Settings, and
  the Monitor has no Globals tab. The tab bar and Monitor dock leave controls reachable.
- **Devices.** A quieter roster ranks exceptions and explains status marks.
  Device details and Wi-Fi settings fold away while keeping key facts visible.
- **Patches.** Grouped manifest tables share column headings, fold event
  fields, and show plain values outside Patch Edit. Show, Seats, Assets and
  Settings share clearer action ranks and spacing; redundant asset target
  reasons are removed.
- **IO.** A device's modules show in the Devices tab as soon as its engine
  creates them, without a Scan or Refresh report: the node announces each
  change to its IO registry.
- **Wi-Fi.** After a Wi-Fi push, a v1.1.0 device sends a report of what it
  actually ended up with, and the Devices tab shows that, not what was sent,
  so a push that didn't take effect shows as "Wi-Fi differs" once the report
  arrives. A v1.0.0 device sends no such report, and a push that moves a
  device off its network may lose it; Refresh report shows the true state.
- **Wi-Fi country.** bopOS no longer manages the Wi-Fi country: that belongs
  to the router. A push no longer sets the regulatory domain, and a domain such
  as `98`, `99` or `00` can no longer break a device's Wi-Fi report (a push
  that ran `iw reg set` against a router advertising another country once left
  every device reading "no Wi-Fi"). The panel has no country picker, the
  summary and the "in sync" check ignore the country, and nothing reads a
  stored one. Older saved lists that carry a country still load. Saved lists
  still write an inert `"country"`, so a v1.0.0 dashboard keeps reading the
  list: the file's own two-letter country if it had one, otherwise `"GB"` as a
  placeholder. Nothing in this release reads, sends or shows it, and it goes at
  the next major release.
- **Master.** A device remembers the last master it heard, across engine
  restarts and reboots, and its engine starts at that level: after a patch
  push, an audio settings change, a crash or a reboot, and with no dashboard
  at all, so a device set up over the network and then booted without one
  plays at the level it was last set to. The dashboard sends master to every
  device that joins, bound to a Seat or not. A device that has never heard a
  master starts at full level, as before, until it joins. A device that keeps
  no state (`UPDATE_MODEL=ephemeral`) forgets master when bopOS restarts on
  it. A v1.0.0 device gets the master when it joins if its engine is already
  running, and loses it at its next engine restart until it is updated.
- **Device setup level.** A device reports the level of its root-installed
  setup and the level its bopOS needs. When the setup is behind (after a
  hand `git pull`, say), the Devices tab flags the device "needs bopos
  update" and says which levels it has and needs. A v1.0.0 device doesn't
  report its levels and isn't flagged.
- **Compatibility.** OSC contract 1.27 adds the unsolicited `/os/io`
  announcement, a report after each applied Wi-Fi push, and an optional,
  ignored `country` in the `wifi-config` request, which drops `country` from
  the `wifi` object. A device now holds master for its engine, with no change
  to the wire, and `/os/report` gains an optional `provision` object. OSC
  contract 1.28 adds the OSCQuery description of the outside input (above)
  and changes no device message. Contract 1.28 · provision level 2 · schema 1.
  **Update the dashboard before or with the devices.** A v1.0.0 dashboard shows
  an updated device as "no Wi-Fi" and can't push Wi-Fi to it, because the
  device's status carries no country. A v1.1.0 dashboard works with devices on
  either release when patches keep the legacy two-array manifest form;
  `controls` manifests require v1.1.0 nodes as described above.
- **Updating a device.** A device on v1.0.0 needs a human to run
  `bopos update` on it once (as `pi`, which runs `bash/update.sh` and
  reinstalls the Wi-Fi helper with sudo, removes bopOS's own
  `/etc/modprobe.d/bopos-wifi-country.conf` and records level 2). The
  dashboard's remote framework update refuses ("Update bopOS needs device
  setup. Run bopos update on this device") until then, so no device runs the
  new Python against the old helper. Until a device is updated, the dashboard
  keeps sending it the country it last reported, so a mixed fleet works, but
  a device whose Wi-Fi already reads "no Wi-Fi" stays that way until it is
  updated. Once it is, the dashboard sees the new revision in its heartbeat
  and asks for a fresh report by itself. A v1.0.0 device is echoed the
  country it last reported; if its reading has moved since, its old helper
  may still set the domain, so Refresh report on it before pushing, or update
  it first. The Imager's `cmdline.txt` country is not touched.

## v1.0.0 (2026-11-12): contract 1.26 · provision level 1 · schema 1

The first numbered release. It collects the framework as it stood in November
2026. Earlier development had no version numbers.

- **Nodes.** Each Raspberry Pi runs its patch locally under systemd. A patch
  is a folder with a manifest declaring its controls. The node keeps playing
  with no network and no laptop present. It sends heartbeats, fires
  clock-synced events, and reports its patch, framework revision and update
  model.
- **Engines.** Pure Data is the supported engine. A SuperCollider demo patch
  ships, but it has not yet been updated to the current contract or run under
  this release.
- **Dashboard.** A FastAPI/WebSocket server with a browser UI. It discovers
  nodes, places them on the room map, distributes patches and assets, and gives
  a performer live control, including a master fader and mute for the room.
  Projects hold the installation's setup. The Devices roster and the header
  show each release (`1.0.0`, or `1.0.0+dev.12` between releases), with the
  git hash on hover. A read-only **Settings** tab shows the dashboard host's
  release, build, git hash, OSC contract and storage schema.
- **Wire.** The OSC contract at version 1.26 ([docs/OSC-CONTRACT.md](docs/OSC-CONTRACT.md)).
  `/os/report` gains an optional `release` string, the node's display version
  (`1.0.0`, or `1.0.0+dev.12.gabc1234` between releases). Heartbeats and the
  update receipt still carry the git hash.
- **Inputs.** I2C peripherals through the node's IO bridge. USB keyboard and
  mouse devices, such as a Makey Makey, reach the patch as `/io/key` and
  `/io/mouse`, verified on hardware. Simulated input and input forwarded from a
  node work in Patch Edit. OSC input from outside apps is routed through the
  dashboard.
- **Updates.** **Update bopOS**, per device or for the fleet, runs unattended,
  reports its phases and reboots only after success. When an update needs new
  privileged setup (a higher provision level), it refuses before changing
  anything. `bopos update` on the device runs that setup with `sudo`. Patches
  reach devices only by dashboard distribution.
- **Releases.** From this version on, devices track public `main`, which
  receives one tagged commit per release ([docs/releasing.md](docs/releasing.md)).
  The tree carries a `VERSION` file, and `bopos version` prints it.
- **A fresh public history.** v1.0.0 is the first commit of this repository.
  A device installed from an earlier checkout can't fast-forward to it; move it
  once over SSH, as [docs/INSTALL.md](docs/INSTALL.md) describes ("Moving a
  device from before v1.0.0"). Update bopOS refuses cleanly until then.
