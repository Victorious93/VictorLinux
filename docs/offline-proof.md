# Offline proof

The Privacy tab answers a narrower question than "is the cable unplugged": which non-loopback destinations this PC has sent IP traffic to since the proof table was loaded, and which new inbound attempts it has seen.

It is not telemetry. Nothing is uploaded, and the admin UI stays on `127.0.0.1`.

## What is counted

`nftables` table `inet victor_netproof` (policy accept, so it does not open or close ports) keeps dynamic sets:

- TCP and UDP, keyed by `ip daddr . meta l4proto . th dport . meta skuid` (and the IPv6 equivalent).
- Other protocols, such as ICMP, keyed without a port.
- Inbound *new* attempts, including ones the default-drop table then discards. Replies to our own outbound traffic are not inbound.

The element timeout is 365 days and is not refreshed, so `nft -j list set` field `expires` is the first-seen time at one-second resolution. A root sampler, `victor-netproof`, reads those sets and `/proc/net/{tcp,tcp6,udp,udp6}`, attaches a program name from the socket inode, and writes `/run/victorlinux/netproof/ledger.json` every few seconds. The ledger is mode `0644` and has no payloads.

Loopback, including IPv4-mapped `127.0.0.0/8`, is dropped. Everything else is one group:

| Group | What lands here |
|---|---|
| Internet | Public addresses |
| Local network | `10/8`, `172.16/12`, `192.168/16`, link-local, ULA, multicast. The hotspot `10.77.0.0/24` is local. |
| Mesh | Tailscale ranges `100.64.0.0/10` and `fd7a:115c:a1e0::/48` |
| Fleet | TCP/UDP port 19970 (the coordinator default) on a local or mesh address |
| Inbound | New inbound attempts. A fleet or LAN peer stays labelled as such inside this table. |

A public address on port 19970 counts as internet. Local, mesh, and fleet rows are not added to the internet tile.

The verdict is **offline** only when the nftables table was read, no set is full, and both the internet group and public inbound are empty. A missing ledger or an unreadable table is **not proven**, never a quiet zero.

## Where to read it

| Edition | Surface |
|---|---|
| Arch | Control Center → **Privacy**. CLI: `victor-diag privacy` (`--json` for the ledger). The plain `victor-diag` report adds one summary line. |
| Debian and Pi | Control Center → **Privacy**. CLI: `victor-ctl diag privacy` or `victor-ctl netproof status`. |

The sampler is `victor-netproof.service`, enabled at boot. It is accounting, not a remote service.

## Limits

- Reloading nftables clears the sets. The count is since that load, which is boot unless the firewall was reloaded.
- Last seen moves when a later sample sees a higher packet counter or the socket is still open. That timestamp follows the sampler interval (about 5 seconds), not the packet itself.
- ICMP is counted. A program name is attached for TCP and UDP sockets the sampler can see; a finished ICMP probe often has no program.
- An ISP that uses `100.64.0.0/10` can appear under Mesh. Public destinations past that hop still count as internet.
- A fleet port other than 19970 is classified by address only. On a LAN or mesh address it still does not count as internet.
- This page does not close the physical check in [the boot checklist](BOOT_CHECKLIST.md). A passing unit test or a network namespace is not a booted PC.

## Tests

`tests/test_netproof.py` reads a fixture `/proc` tree (including an IPv4-mapped IPv6 address and the kernel's documented `010310AC:9C4C` example) and, when `sudo -n unshare --net` works, loads `airootfs/etc/nftables.conf` in a network namespace. The namespace test skips when it is unprivileged. Validate installs `nftables` and runs the file with the rest of `pytest`.
