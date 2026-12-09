# Outside OSC input

Send outside apps (qtable, Max, Ableton, TouchOSC) to **UDP 5552 on the
dashboard machine**. Any source may send. Messages follow the active target:
Live, Simulation or Patch Edit. The dashboard owns the clock and stamps events
before fan-out, so the sender supplies only fields.

The normative rules are [OSC-CONTRACT.md §4.3](OSC-CONTRACT.md#43-outside-app-input);
[PORTS.md](PORTS.md) lists all transport ports. Tests can override the input
with `--input-port` (default 5552).

The same number serves a description of the input over HTTP; see
[Browse the input with OSCQuery](#browse-the-input-with-oscquery).

| Address | Arguments | Effect |
|---|---|---|
| `/<target>/<identity>` | declared event fields or parameter arguments | short form, when unambiguous |
| `/<target>/e/<identity>` | declared event fields | event, stamped with now + event lead |
| `/<target>/p/<identity>` | parameter arguments | parameter, including fades, loop and lfo grammar |
| `/point`, `/point/clear` (short forms `/pt`, `/pt/clear`) | point arguments from §4.1 | point messages, unchanged; both spellings reach devices as `/pt` (devices and boxes only need `/pt`) |
| `/bop/master` | `<0..1> [duration]` | immediate master or linear fade |
| `/bop/mute` | `<0|1>` | execution MUTE ALL |
| `/bop/lead` | `<whole ms: 0..10000>` | persistent event lead |

A target is `all`, a seat number (for example `12`), a group selector (`g3`),
or its group name (`spot1`). Group names resolve to selectors before sending.
Identities are slash-separated paths from the active patch's `bopos.patch.json`.
Only declared messages are accepted. Live and Simulation use the fleet patch;
Patch Edit uses the edited patch.

Declare parameters and events together in one ordered `controls` list:

```json
{"engine":"pd", "entrypoint":"main.pd", "controls":[
  {"path":["texture"], "name":"density", "kind":"float", "min":0, "max":1},
  {"path":["texture"], "name":"snap", "kind":"event", "fields":[]}
]}
```

These declarations accept `/all/p/texture/density 0.5` and
`/all/e/texture/snap`. List order affects presentation only. Legacy `params`
and `events` arrays still load; a changed save writes `controls`, while an
unchanged save preserves the original bytes. `/os/params` serves either form
verbatim. See [the manifest contract](OSC-CONTRACT.md#8-patch-manifest-and-parameters).

The dashboard's **OSC** tab generates its reference from the active patch.
**Parameters and events** lists both kinds in the patch's order, with a node's
own entries before its sub-nodes. A `p` marks a parameter and an `e` an event;
each row shows its full address, OSC type tags and kind. Optional tags appear
in brackets. Open a row for its signature, a copyable example and an argument
table: **#**, **Argument**, **Type**, **Min**, **Max**, **Default**, **Required**
and **Out of range**. Argument positions count from zero. Enum options show
their numeric indices; toggles accept 0 or 1. The table scrolls locally on a
phone.

The **Target** picker above the list rewrites its addresses and examples.
Groups use their names by default (for example `group spot1 · g3`); the
**Targets** card lists **All**, **Seats** and **Groups** separately, with each
group's **by name** address followed by its **by id** address. A name can change;
`g<id>` remains stable. Examples are Copy only.

Numeric parameter rows also show **Fades, loops and LFOs**: **Fade**, **Fade
from**, **Segments**, **Loop**, **LFO** and **Stop**, with signatures and examples
built from that parameter's address and range. A duration is milliseconds or
text such as `250ms`, `10s`, `1.5m` or `2h`. Each message replaces the previous
one; `stop` holds the value reached, and `c:<n>` may end a fade. See
[OSC-CONTRACT.md §3.3](OSC-CONTRACT.md#33-parameter-automation-grammar-p-plane) for the full grammar.
Text parameters have no automation forms.

Every declared control accepts the short form `/<target>/<identity>`. The
manifest refuses identities shared by parameters and events, and identities
whose first segment is `os`, `io`, `sync`, `e` or `p`. Explicit `/e/` and `/p/`
forms remain accepted.

Events accept up to 16 declared float/int/toggle/enum/text fields, in order.
Numbers coerce to their declared OSC type; integer kinds require whole numbers.
Out-of-range finite numbers clamp to the declared range. Omitted trailing
optional fields take their defaults; required omissions, extra fields, invalid
types or invalid text are rejected. Text is 1–255 printable ASCII bytes without
whitespace; integers have magnitude at most 2^24. Do not include a time or the
`"0"` sentinel on this input. Lead zero makes the dashboard send fire-on-arrival;
otherwise it stamps a shared deadline. Sender bundle timetags are ignored.

Parameters retain their argument grammar, including node-side automation.
Their values and automation are recorded for dashboard UI and catch-up.
Point frames pass through, and the sender becomes the driver of the fleet's
points. While it drives, the dashboard sends no authored motion, edit or clear,
and a device's catch-up carries the set last sent. The Seats tab's Take over
sends one full authored frame once the outside sender has been silent for two
seconds.

Master duration accepts milliseconds as a number or a duration such as `250ms`,
`10s`, `1.5m`. The dashboard sends steps at about 25 Hz and the UI follows.
Any new master value cancels a fade. The destination is saved at fade start.
Mute follows execution state; lead persists in the project.

Examples using `oscsend` (replace `192.168.1.10` with the dashboard IP, and
identities/fields with declarations in your patch):

```sh
# Declared event hit with one float field; dashboard supplies the time.
oscsend 192.168.1.10 5552 /all/e/hit f 0.8
# Same event for a named group, using the short form.
oscsend 192.168.1.10 5552 /spot1/hit f 0.8
# Typed fields: text, float, toggle. No timestamp.
oscsend 192.168.1.10 5552 /all/e/trig/play sfi samples/spot1 0.75 1
# Declared parameter automation.
oscsend 192.168.1.10 5552 /12/p/gain fs 0.5 2s
oscsend 192.168.1.10 5552 /bop/master fs 0.25 3s
oscsend 192.168.1.10 5552 /bop/mute i 1
oscsend 192.168.1.10 5552 /bop/lead i 500
```

There are no OSC error replies. Recent rejections and clamps are kept in an
in-memory ring of 50 entries, available in dashboard state (`osc_input.recent`),
with time, sender, address and reason. Restart clears it.

## Browse the input with OSCQuery

The dashboard describes this input over HTTP on **TCP 5552** (override with
`--oscquery-port`), on every interface, following the
[OSCQuery](https://github.com/Vidvox/OSCQueryProposal) proposal. The OSC tab
shows the address to give a client. It is read-only: nothing sent over HTTP
changes state or sends OSC.

```sh
curl "http://192.168.1.10:5552/"                      # the whole tree
curl "http://192.168.1.10:5552/all"                   # one target's subtree
curl "http://192.168.1.10:5552/0/gain?VALUE"        # one attribute
curl "http://192.168.1.10:5552/?HOST_INFO"            # name, OSC port, transport
```

The tree lists `/bop/master`, `/bop/mute`, `/bop/lead`, `/point` and
`/point/clear`, and for `all`, every group by name and every Seat by number,
`/<target>/<identity>` for what the active patch
declares, with parameters and events together in manifest tree order. Every listed target has the same subtree, so a client can read one
and apply it to the others. A parameter shows its current value where the
dashboard knows one, and four automation forms (fade to, fade from–to, stop,
LFO) as overloads; the other forms of
[§3.3](OSC-CONTRACT.md#33-parameter-automation-grammar-p-plane) are named in its
description. Every method and overload also names its arguments in
`ARGUMENT_NAMES`, one per type tag (an event's are its field names), so a
client can label them; HOST_INFO lists it among its extensions. An address the
tree doesn't list answers 404.

The tree is a subset of what the port accepts: `g<id>` selectors, a Seat
number with no Seat, explicit `/p/` and `/e/` forms and `/pt` still work and aren't listed.
OSCQuery clients can discover the dashboard on the local network as `bopOS` via
mDNS (`_oscjson._tcp`); a name clash is renamed automatically. The advertisement
lasts while the listener is up. Discovery uses the usable IPv4 addresses present
at startup; after a network change, restart the dashboard to refresh them.
If advertising fails, a dashboard notice explains
that the HTTP address still works. `--no-oscquery-mdns` disables discovery for
isolated tests. There is no WebSocket, so a client sees a change when it fetches again. A parameter or event may carry an optional one-line
`description` in `bopos.patch.json`, which the tree shows.

Device administration remains on node port 6660, as specified in
[the contract](OSC-CONTRACT.md). For example,
`/all/os/to <uid> enabled <0|1>` sets one physical device's output permission;
its receipt is `/os/enabled <uid> <device-enabled> <output-enabled>` on 5550. The input intentionally accepts only the
commands above. Low-level device-wire events on 6660 still require the exact
string `"0"` for fire-on-arrival or a dashboard-clock nanosecond timestamp.
Outside clients should use 5552 for synchronized events.

Typed fields require all nodes updated to v1.22 or later and migrated `fields`
manifests pushed with the framework update; older nodes silently drop them.
