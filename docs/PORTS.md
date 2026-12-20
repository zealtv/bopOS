# Port map

Every port bopOS uses, on one page. This is a quick reference; the
normative table and transport rules are [OSC-CONTRACT.md §4](OSC-CONTRACT.md).
Ports are fixed in production — nothing here is configurable per venue, except
the dashboard's optional NTP port, which Settings → Time server chooses. For
the complete message-by-message list (every address you can construct by
hand, with the port it goes on), see
[OSC-REFERENCE.md](OSC-REFERENCE.md).

## The ten ports

The ratified map has five LAN ports, one of them TCP, and five localhost ports.
The dashboard's NTP port, off by default, comes on only when Settings →
Time server serves time (v1.29); it is UDP 123 unless Settings names another.
LAN ports 5550, 5551, 5552 (UDP and TCP) and 6660 are active; 5551 carries only leased development IO
streams. IO control replies and leased bundle copies on 7771 ship in v1.21.

| port | scope | listener | sender | carries |
|---:|---|---|---|---|
| **5550** | LAN | dashboard | `bopos.py` on every node | heartbeats, status, command replies |
| **5551** | LAN unicast | dashboard | `bopos.py` | leased development IO value streams to the requesting host |
| **5552** UDP | LAN | dashboard | outside OSC apps | declared events/parameters, points and `/bop/*`; follows the active target (§4.3) |
| **5552** TCP | LAN | dashboard | OSCQuery clients | HTTP: a read-only description of what the UDP input accepts (§4.3) |
| **123** (configurable) | LAN | dashboard, only while serving time | NTP clients (chrony on nodes) | NTP: the host's time; off by default (§4.4) |
| **6660** | LAN | `bopos.py` (sole binder) | dashboard | fleet commands, events, point frames |
| 6661 | localhost | active engine | `bopos.py` | the selector-stripped engine surface |
| 6662 | localhost | active engine | `python/io/main.py` | bundled peripheral sensor data and IO control replies |
| 7770 | localhost | `bopos.py` | active engine | engine requests: config, store, load, report, admin (v1.7) |
| 7771 | localhost | `bopos.py` | `python/io/main.py` | IO control replies and original poll bundles while leased |
| 8880 | localhost | `python/io/main.py` | active engine, `bopos.py` | peripheral and I/O commands |

```mermaid
flowchart LR
    dash["dashboard"]
    subgraph node [each node]
        bopos["bopos.py"]
        engine["engine"]
        io["io bridge"]
    end
    external["outside OSC app"] -- "5552 UDP" --> dash
    external -- "5552 TCP · OSCQuery" --> dash
    dash -- "6660" --> bopos
    bopos -- "5550" --> dash
    bopos -- "5551 · leased IO values" --> dash
    bopos -- "6661" --> engine
    engine -- "7770" --> bopos
    io -- "6662" --> engine
    engine -- "8880" --> io
    bopos -- "8880" --> io
    io -- "7771" --> bopos
```

## Rules worth remembering

- **`bopos.py` is each node's only LAN citizen.** Engines and patches never
  bind 6660 or send on 5550/5551 — engine death therefore never looks like node
  death.
- **Broadcast vs unicast:** 6660 traffic is broadcast only for genuinely
  one-to-many, low-rate, idempotent messages (heartbeat requests, events,
  point frames, mute, master). All request/reply traffic returns unicast to
  the requester on 5550. Leased development IO bundles use unicast 5551,
  independently of control and heartbeat traffic.
- **Audition instances move the number, not the shape:** a preview engine on
  the laptop is assigned its own port via `BOPOS_ENGINE_PORT` and receives
  exactly the same selector-free surface as a production engine on 6661.
- **Firewalls:** the dashboard machine must accept UDP 5550, 5551 and 5552 inbound, and
  TCP 5552 for OSCQuery clients, and be able to broadcast UDP 6660 on the
  installation network. OSCQuery discovery uses shared mDNS multicast UDP 5353
  on the local network (`_oscjson._tcp`); it advertises the bound TCP port.
  While Settings → Time server serves time, it must also accept its NTP port
  (UDP 123 by default) inbound.
