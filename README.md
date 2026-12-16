<!-- This README is in English. -->
<!-- 🇧🇷 Este README está em inglês. Há uma versão em português em README.pt-BR.md (na raiz do repositório). -->

<p align="center">
  <img src="assets/thumbnail.svg" alt="TP-Link Deco S7 — Home Assistant integration" width="640">
</p>

<h1 align="center">TP-Link Deco S7 — Home Assistant integration</h1>

<p align="center">
  <em>Local, cloud-free integration for the TP-Link Deco S7 mesh system.</em><br>
  <strong>🇬🇧 English README below · 🇧🇷 versão em português: <a href="README.pt-BR.md">README.pt-BR.md</a></strong>
</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-1.1.0-blue">
  <img alt="HACS" src="https://img.shields.io/badge/HACS-custom-orange">
  <img alt="HA" src="https://img.shields.io/badge/Home%20Assistant-2024.11%2B-41BDF5">
  <img alt="local" src="https://img.shields.io/badge/iot__class-local__polling-green">
</p>

---

A native Home Assistant integration for the **TP-Link Deco S7** mesh Wi-Fi system. It talks
to the router **entirely on your LAN** — no cloud account, no polling server — using the
Deco's local admin API (a reverse-engineered vxWorks **RSA + AES** protocol) plus **UPnP**
for exact WAN traffic counters.

> **Built specifically for the Deco S7.** The S7 speaks an older local protocol than most
> current Deco models, so it needs a dedicated integration — this one is purpose-built for it.
> It started life as a Home Assistant add-on (a small Flask REST server) and was rebuilt as a
> proper `custom_component`.

> **Since v1.1.0 it also supports LuCI-based Decos as the main router**, tested live on a
> **Deco BE22 V1 (firmware 1.3.5)** with an S7 as a wired satellite. The protocol is detected on
> the first login: LuCI (`/cgi-bin/luci/;stok=/login?form=keys|auth|login`) or the S7's legacy
> vxWorks session. UPnP control URLs are discovered over SSDP, because the BE22's miniupnpd
> changes them on every boot, and its counters are **not** swapped (unlike the S7).

## Features

- **Per-client `device_tracker`** — one presence entity per connected device (aggregated by
  MAC, so it merges with devices other integrations already expose). IP, connection type,
  signal and estimated monthly usage live in the attributes.
  You choose exactly which clients become entities via an **allow-list** in *Options*.
- **Exact WAN data usage** via UPnP — total / today / this month / download / upload, with
  `state_class: total_increasing` so it feeds HA long-term statistics and the Energy
  dashboard. **Wrap-safe** (handles the router's 32-bit counter rollover and reboots) and it
  keeps a persisted daily/monthly history that the TP-Link app throws away.
- **Estimated per-client monthly usage** — the router only exposes *instantaneous* per-client
  speed, not cumulative bytes, so usage is estimated by integrating speed over time
  (includes LAN traffic; not exact). Good enough for a per-device ranking.
- **Mesh / router info** — Deco nodes with signal / parent / backhaul type, WAN status
  (incl. native IPv4), external IP, firmware version, Wi-Fi SSID, and **CPU / memory**
  (note: the firmware serves these cached, so they change slowly).
- **Read node logs** — a `deco_s7.fetch_syslog` service and a **Fetch syslog** button pull the
  local syslog from the **main Deco and every satellite**, save them to `config/deco_logs/`,
  and show the last lines in a notification. (The main node is read through the integration's
  own session; satellites are read by logging into each node directly.)
- **Pause/resume switch** — the Deco only allows **one** admin session at a time, so opening
  the official app fights the integration for it. Flip **Auto-update (polling)** off before you
  open the app; flip it back on when you're done.
- **Controls** — `Reboot` button (all nodes) + per-node reboot buttons + a `deco_s7.reboot`
  service (single node by MAC). A `Reset WAN counter` button (diagnostic, disabled by default).
- **Config Flow** — set up entirely from the UI, no YAML. Change the password, pick tracked
  clients, and tune update/UPnP intervals and the timezone offset in *Options*.

## Entities

| Entity | Type | Notes |
|---|---|---|
| Connected clients | sensor | count of online clients; full light list in attributes |
| Deco nodes | sensor | node list + mesh topology in attributes |
| WAN status | sensor | `wan` + native `wan_ipv4` in attributes |
| CPU / Memory | sensor | router health (firmware-cached, slow to change) — diagnostic |
| Total data (historic) | sensor | exact WAN bytes (GB), cumulative since setup / last reset, `total_increasing` |
| Data usage today / this month | sensor | exact WAN bytes for the current day / calendar month |
| Total download / Total upload | sensor | GB, `total_increasing` |
| Monthly data usage | sensor | **estimated per-client** usage this month; per-device ranking in `clients` |
| Usage history | sensor | daily/monthly history in attributes — diagnostic |
| Firmware / Wi-Fi SSID | sensor | diagnostic (firmware disabled by default) |
| External IP | sensor | via UPnP |
| Node status | sensor | one per Deco node (master is merged into the hub device) |
| `device_tracker.<client>` | device_tracker | one per allow-listed client (presence + attributes) |
| Auto-update (polling) | switch | pause/resume router polling |
| Reboot (all / per-node) · Fetch syslog · Reset WAN counter | button | |

> **UPnP label quirk:** on the Deco S7 the UPnP counters are **swapped** — `TotalBytesSent`
> is actually **download** and `TotalBytesReceived` is **upload** (confirmed by controlled
> test). The integration already corrects this. UPnP counts **WAN** traffic only (not internal
> LAN), so it reads lower than the TP-Link app, which includes LAN.

## Requirements

- A Deco S7 reachable on your LAN, with the **local admin password** (the same to log on deco app).
- Home Assistant **2024.11** or newer.
- `pycryptodome` — installed automatically (declared in the manifest).

## Installation

### HACS (custom repository)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/gugahdl/ha-deco-s7`
   as category **Integration**.
2. Install **TP-Link Deco S7**, then restart Home Assistant.
3. **Settings → Devices & Services → Add Integration → TP-Link Deco S7**, enter host + password.

### Manual

Copy `custom_components/deco_s7/` into your HA `config/custom_components/`, restart, then add
the integration from the UI.

## Configuration (Options)

Everything is set from the UI. In the integration's **Options** you can:

- **Tracked clients** — the allow-list: only the clients you pick become `device_tracker`
  entities. Empty = none (opt-in from scratch).
- **New password** — rotate the admin password (validated before saving).
- **Client list interval** — how often the client list is refreshed: 3 / 15 / 30 / 60 / 120 s.
- **General data interval** — nodes / WAN / CPU refresh (default 30 s).
- **UPnP interval** — WAN-totals refresh (default 60 s).
- **Timezone offset (minutes)** — for the daily/monthly WAN buckets (e.g. `-180` = UTC-3).

## How it works

The Deco S7 doesn't expose the newer web-admin API found on more recent Deco models. Instead
it speaks an older **vxWorks** scheme over a raw socket:

1. `POST /?code=7` → challenge; the session id is an XOR cipher of the challenge + `MD5(password)`.
2. A GDPR/key handshake returns an **RSA** public key.
3. The password is RSA-encrypted to log in; an **AES** key/IV pair is registered with the router.
4. API calls are `POST /admin/<endpoint>?form=<form>` with an RSA-signed header and an
   AES-encrypted JSON body; responses are AES-decrypted JSON.

WAN byte counters come from the router's **UPnP IGD** service. See `custom_components/deco_s7/deco_api.py`
and `upnp_client.py`.

## Limitations & notes

- **Single session.** The Deco allows one admin session at a time. Normally the integration is
  the only one, so fast polling is fine — but while the **official app is open**, the two will
  fight for the session (use the pause switch). Polling the router itself is light: CPU doesn't
  move even at 3 s.
- **CPU / memory are firmware-cached** — they update slowly, not second-by-second.
- **No reliable live per-client speed.** The Deco's local `client_list` reports a per-client
  `down_speed`/`up_speed`, but validated against ground truth (OS counters) it only "wakes up"
  under very heavy traffic and is off/erratic otherwise — so it is **not exposed**. For
  real-time throughput use the router's **WAN total** (Home Assistant's built-in *UPnP/IGD*
  integration adds download/upload speed sensors), and for a specific PC an OS-level exporter
  (e.g. Libre Hardware Monitor) read via a REST sensor. Accurate per-*device* speed only exists
  in the TP-Link app/cloud.
- **Exact per-client bytes are not available locally** — that data lives in the cloud/app.
  The monthly per-client usage here is a rough local *estimate* (built on the same weak speed
  field, so treat it as indicative only).
- **Write surface is limited.** The read API is rich and reliable; on the write side only
  `reboot` is confirmed. The firmware exposes many more setters (client block, QoS, LED,
  port-forwarding, reboot schedule…) but each needs its exact `form`/payload decoded first.
  As those are mapped they'll appear here as switches/selects (e.g. a **block** switch on each
  client — which is why clients are first-class devices).

## Disclaimer

This is an **unofficial, community** project. It is **not affiliated with, authorized, or
endorsed by TP-Link**. "TP-Link" and "Deco" are trademarks of their respective owners and are
used here only to describe compatibility. The integration talks **only to a device you own, on
your own network, with your own credentials**; it does not bundle or redistribute any TP-Link
firmware, software, or certificates. It was built by reverse-engineering the device's **local**
API for **interoperability** and personal use. No warranty — **use at your own risk**.

## Credits

Local-protocol reverse engineering and the original add-on by the project author, built with
the help of Claude Code.

## License

[MIT](LICENSE).
