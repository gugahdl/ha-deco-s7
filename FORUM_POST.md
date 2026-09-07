# Home Assistant Community forum — announcement draft (English)

> Suggested category: **Share your Projects! → Custom Integrations**
> Suggested title: **TP-Link Deco S7 — a local (no-cloud) custom integration**

---

**TP-Link Deco S7 — local custom integration (no cloud)**

Hi everyone! 👋

I built a Home Assistant **custom integration for the TP-Link Deco S7** mesh system and wanted
to share it with the community.

The S7 is a bit of an odd one: it speaks an **older local protocol** than most current Deco
models, so the general-purpose Deco integrations don't cover it. So I made one **specifically
for the S7**. Everything runs **locally** — no cloud account and no separate server. It talks to
the router on your LAN using its local admin API (a reverse-engineered vxWorks **RSA + AES**
scheme) plus **UPnP** for exact WAN traffic counters.

**A bit of history:** it started as a Home Assistant **add-on** (a small Flask REST server that
HA read via REST sensors). That worked, but the add-on model had limits (a separate service, the
16 KB attribute cap, YAML sensors…), so I rebuilt it from scratch as a proper
**`custom_component`** with a Config Flow, native entities and per-client devices.

**What you get:**

- 📡 **Per-client `device_tracker`** — presence per device, aggregated by MAC (merges with
  devices your other integrations already expose). You pick which clients become entities via an
  allow-list.
- ⚡ **Per-client speed sensors** in **Mbit/s** (like the app), refreshed every 3 s, disabled by
  default — enable them on the devices you care about.
- 📊 **Exact WAN usage** via UPnP — total / today / this month / download / upload, `total_increasing`
  (feeds long-term statistics + the Energy dashboard), wrap-safe, with a persisted daily/monthly
  history the app throws away.
- 🌐 **Mesh & router info** — nodes with signal / parent / backhaul, WAN status, external IP,
  firmware, Wi-Fi SSID, CPU/memory.
- 🧾 **Read the node syslog** — a service + button that pull the local log from the main Deco
  **and every satellite**, save them under `config/deco_logs/`, and show the last lines in a
  notification.
- 🔁 **Reboot** (all nodes / per node / service) and a **pause-polling switch** (handy because the
  Deco only allows one admin session at a time — pause it before opening the official app).
- 🛠️ **Config Flow** — set up entirely from the UI; change the password and tune intervals in
  *Options*.

**Install (HACS custom repository):**

1. HACS → ⋮ → *Custom repositories* → add `https://github.com/gugahdl/ha-deco-s7`
   (category *Integration*).
2. Install **TP-Link Deco S7**, restart HA.
3. *Settings → Devices & Services → Add Integration → TP-Link Deco S7*, enter host + local admin
   password.

**Repo:** https://github.com/gugahdl/ha-deco-s7 (README in English, with a Portuguese
version included).

**Notes & honesty:**

- The router only exposes *instantaneous* per-client speed, so per-client **usage** is a local
  *estimate* (the exact bytes live in the cloud/app). WAN **totals** via UPnP are exact.
- The **read** side of the API is rich; on the **write** side only reboot is confirmed so far.
  More controls (client block, QoS, LED…) will follow as I decode each one — clients are already
  first-class devices so a per-client *block* switch can drop in later.
- It's an **unofficial** project — **not affiliated with or endorsed by TP-Link**; it only talks
  to a device you own, on your network, with your credentials. Free and open source (MIT).

Feedback, testers and PRs very welcome — especially from other S7 owners. Enjoy! 🙌
