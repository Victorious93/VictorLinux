# Offline proof panel

VictorLinux says it has no telemetry and no cloud fallback. This panel lets you check that claim on your own PC instead of taking it on trust:
**how many connections left this machine since boot, to where, by which program, and when.** The numbers come from the kernel, not from the apps.

![Offline proof tab rendered by tests/browser_netproof.js from a fixture snapshot](media/offline-proof.png)

*Rendered by the browser test from fixture data (it is not a capture from a booted PC).*

## Where to see it

| | Arch edition | Debian edition |
|---|---|---|
| Control Center | **Offline proof** tab (web UI, served on 127.0.0.1 only) | **Offline proof** tab (Tk) |
| Command line | `victor-diag net` (also `--brief`, `--json`, `--watch`) | `victor-ctl net` (also `--brief`, global `--json`) |

`victor-diag net` exits 0 when nothing reached the internet, 1 when internet connection attempts were seen, and 2 when it cannot measure (monitor stopped, rules missing).

## What it counts

* A **connection** is the first packet of a new flow leaving (or arriving at) a non-loopback interface, answered or not. A TCP SYN that is retransmitted is still one connection; two UDP datagrams on one socket are one flow.
* **Loopback never counts.** Anything this PC says to itself (the Control Center, the local model server, the API on 127.0.0.1) is excluded, including traffic to the PC's own LAN address, which the kernel routes over loopback.
* Each row has the destination address, protocol and port (with a service hint such as DNS, HTTPS or NTP), the local user, the interface it left through, the count, and first-seen / last-seen times.
* **Three outbound groups, kept apart:** *Internet*, *Local network* (router, DNS, your phones, anything private or link-local) and *Victorious Mesh* (tailscale). The headline number is the internet group only, so switching on the API, fleet, hotspot or Mesh does not blur it.
* **Inbound** is a separate section: new connections that other devices opened toward this PC (for example a phone using the API or the fleet coordinator), by source, port and interface. Closed ports are counted too, so a scan shows up.
* **Program** names are best effort (see limits below). Known owner-enabled programs such as `tailscaled` carry a short note.

## How it works

1. `victor-netproof.service` (root, starts at boot after `nftables.service`) runs `victor-netproofd`. If the table is missing it loads one small nftables table, `inet victor_netproof` (the text is `netproof.RULES`), once. The rules sit at priority -150 on the output and input hooks, accept every packet, and only add the flow to a counting set. They never drop, reject, redirect or log.
2. The kernel keeps, per destination, protocol, port, user and interface, a packet counter and a timeout whose remaining time gives the first-seen time. Named counters keep the grand totals, so anything that could not be itemised (a full table, or a packet with no owning socket) is reported as "not itemised" and stops the headline from claiming zero.
3. The monitor reads the table every 2 s, adds last-seen times and program names from `/proc/net/*` and `/proc/*/fd`, and writes `/run/victorlinux/netproof/snapshot.json` (world-readable, in RAM, gone at shutdown).
4. The Control Center, `victor-diag net`, `victor-ctl net` and the Tk tab only read that file. They need no privileges and make no network connection.

The monitor's systemd unit allows only `AF_NETLINK` and `AF_UNIX` sockets, so the monitor itself cannot reach the network. The existing firewall file (`/etc/nftables.conf`) is not touched: if these rules ever failed to load, the firewall would be unaffected.

## When it will not show a zero

* Monitor not running, or its snapshot older than 15 s: **Not measuring**.
* Counting rules missing (for example someone flushed the ruleset): **Not measuring**; a counter reset is listed on screen with its time.
* Some outbound connections counted but not itemised: **unknown**, not clean.

## Limits (read these before relying on it)

* Counting starts when the monitor loads its rules during boot. Anything earlier (firmware, the initramfs) is not covered.
* Program names come from a 2-second socket sample: very short connections show "not captured". Counts, destinations, users, ports and first-seen times are kernel data and complete. Last-seen is sampled, and "-" means the monitor did not see the count change.
* Addresses are shown as addresses. Nothing is looked up, because a reverse-DNS lookup would itself be an outbound connection.
* It sees this PC's own traffic. It is not a way to inspect what other machines do, and it does not look inside encrypted traffic.
* A user with root on the PC can change the kernel rules, as with any local measurement. The panel reports the resets it can detect.
* Expect to see ordinary housekeeping if the network is up: DHCP, DNS to your router, and (if the image enables it) clock sync. They are shown, not hidden; that is the point.

## Tests

| What | Test | Needs |
|---|---|---|
| Real kernel: the exact RULES loaded into real nftables in a throw-away network namespace, real connections over a veth pair, loopback excluded, retransmits and UDP flows counted once, internet/LAN/inbound split | `tests/test_netproof_kernel.py` (CI runs it as root with nftables installed and fails instead of skipping) | nft, ip, unshare |
| Classification, nft JSON parsing, honest summaries, monitor logic, /proc parsing, CLI, wiring, Debian parity, Tk tab (stub toolkit) | `tests/test_netproof.py` | nothing |
| The tab in Chromium: traffic, clean, and "not measuring" states, brand colours, no external requests | `tests/browser_netproof.js` | Playwright |

None of this has been booted on real hardware: the monitor service, the unit's sandboxing and the boot-time ordering are checked by tests and review only, not by a real boot.
