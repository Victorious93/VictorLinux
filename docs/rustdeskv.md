# RustDeskV built into VictorLinux

RustDeskV ([Victorious93/rustdeskV](https://github.com/Victorious93/rustdeskV), Victorious's RustDesk fork) is preinstalled in
the Arch **headless** and **gui** images and in the Debian edition (which is GUI-only today). It is an included but
removable package: the image builds with or without it, and nothing else in VictorLinux depends on it.

Labels: **[Certain]** = in the code and covered by tests; **[Likely]** = reasoned from RustDesk's source, not run;
**[Guessing]** = not confirmed. Image and boot checks run in CI; no physical PC has been tried.

## What you get

| Edition | RustDeskV client window | Host service (unattended access) |
|---|---|---|
| Arch **gui** | yes: menu entries *RustDeskV* and *RustDeskV host setup* (Openbox), desktop file, optional autostart | yes, after you set a password |
| Arch **headless** | no desktop, no window | yes, after you set a password (`victor-rustdeskv setup` on the console or over SSH) |
| Debian (GUI) | yes: Xfce menu entries and optional autostart | yes, after you set a password |
| Arch **empty** | not included | not included |

The Raspberry Pi edition is not covered (arm64 needs a different RustDesk package).

## Unattended access needs YOUR password (no default exists)

`victor-rustdeskv.service` is **enabled**, but it only starts when `/var/lib/victorlinux/rustdeskv/enabled` exists, and only
`victor-rustdeskv setup` creates that file. Until then the host is not running and nothing can connect [Certain].

```sh
victor-rustdeskv setup      # hidden prompt, 10+ characters, asked twice
victor-rustdeskv status     # ON/OFF, your RustDeskV ID, which servers it uses (no secrets)
victor-rustdeskv disable    # stop and stay off until the next setup
victor-rustdeskv reset      # disable and delete this PC's ID and password
```

What setup does [Certain for the logic, Likely for RustDesk's side]:

1. Checks the self-hosted server configuration and password (length, printable ASCII, not a trivial one). The password goes to the root helper on **stdin**, never in
   a file, setting, log or the Control Center.
2. Starts the service, which applies the policy `verification-method=use-permanent-password` and `approve-mode=password`
   on every start: no one-time passwords, no click-to-accept. If RustDeskV does not confirm the policy within 45 s the unit
   stops (fail closed).
3. Sets the permanent password with `rustdesk --password`. RustDesk's CLI takes it as an argument, so it is visible in the
   process list for a moment on this single-user live system. The helper masks it in every error.
4. If it fails, the marker is removed and the service stopped: nothing stays half-configured.

Persistence follows the rest of VictorLinux: on persistent storage the RustDeskV config (ID, keys, password hash) is kept in
`security/rustdeskv/` (Arch) or `rustdeskv-host/` on VICTORDATA (Debian) and bind-mounted over `/root/.config/rustdesk`; in a
temporary session it lives in RAM and you run `setup` again after power-off. The image contains no ID, key or password.

The host opens no inbound port (the private server below is separate): RustDesk connects out to a rendezvous/relay server. The nftables policy is left unchanged (no RustDesk port is added). Direct IP access stays at RustDesk's default (off) [Likely].

## Your own private server on this PC

VictorLinux can run the RustDesk ID server (`hbbs`) and relay (`hbbr`) itself. It is **off until you turn it on**.

```sh
victor-rustdeskv server on        # only your Victorious Mesh (Tailscale/Headscale) devices can reach it
victor-rustdeskv server on lan    # only devices on your home network can reach it
victor-rustdeskv server info      # ID server, relay, public key, and a QR code for your phone
victor-rustdeskv server off       # stop it; the key is kept, so devices stay configured
victor-rustdeskv server reset     # stop it and delete the key
victor-rustdeskv setup            # then: let your other devices control THIS PC (your own password)
```

On each other device: RustDesk > Settings > Network > ID/Relay server. Enter the ID server, relay server and key that
`server info` shows, and leave the API server empty. Every device needs the same key.

What keeps it private and secure:

* **No public access.** Neither mode opens anything to the internet, and VictorLinux never touches your router. Do not
  port-forward 21115-21117.
* **Firewall** [Certain, tested in network namespaces]: TCP 21115-21117 and UDP 21116 open only for one interface and one
  private network (your home subnet, or the mesh range), and close when the server stops. The web-client ports 21118/21119
  stay closed. In `lan` mode the rule names the subnet you were on; on a network with a different subnet nothing is open.
* **Second lock** [Likely, set in the unit files]: both services have `IPAddressDeny=any` plus private ranges, so they cannot
  be reached from, or contact, a public address. This also stops the upstream server's daily update check.
* **Key required** [Certain, tested]: a client without this server's key is refused by both the ID server and the relay.
  The key is not a password: each PC still asks for its own RustDesk password.
* **Unprivileged**: both run as throwaway system users with no capabilities and a read-only system.
* Anyone who can reach the server can still register an ID on it. Keep it on a network you trust; `mesh` is the tighter choice.

`server on` also points this PC's own RustDeskV host at the server, by writing `/etc/victorlinux/rustdeskv-relay.conf`
(left alone if you had configured another server there). `server off` puts the previous file back.

After a reboot: an installed system starts the server again. A live USB does not; run `server on` again. Its key is kept
on VICTORDATA when you have one, so your devices need no change. The data drive is never allowed to turn the server on by
itself (it is untrusted storage). The key sits in a root-only folder on that drive (`rustdeskv-server/` on the Debian edition).
Someone who can edit the drive on another computer could swap it; `server reset` makes a fresh one. A home-network address can change: if `server info` warns about it, run `server on lan`
again, or reserve the address on your router.

**Which machine should run it?** A server is only useful while it is on. A PC that sleeps, or a live USB, is fine for a
session; for reach at any time use an always-on box (such as a Raspberry Pi running the
[RustDeskV server kit](https://github.com/Victorious93/rustdeskV/tree/master/deploy/private-server)).

The server is the unmodified upstream [rustdesk-server](https://github.com/rustdesk/rustdesk-server) 1.1.16 release
(AGPL-3.0), checked against a pinned SHA-256 at build time. `--no-rustdeskv` leaves it out too. In-place package updates
do not add it to an older image; build a new one.

**Not tested yet:** real devices connecting through it, the phone QR scan, and a physical PC.

## Pair your devices

Pairing limits which RustDeskV IDs may try to control this PC. The password still decides who gets in, and an ID is
reported by the connecting device, so it is not proof of identity.

```sh
sudo victor-rustdeskv code --name pc      # give this code to the other device
sudo victor-rustdeskv pair RDV1....       # paste the other device's code, then confirm
sudo victor-rustdeskv list
sudo victor-rustdeskv unpair phone        # also change the password if you no longer trust it
```

On a phone, use [`rustdeskv` in Termux](https://github.com/Victorious93/rustdeskV/blob/master/docs/COMMAND_LINE.md).
`sudo` needs the owner password, so set one at first start (Debian edition). Without admin rights `pair` only remembers
the device and does not lock the PC. Not tested with a real RustDeskV, phone or PC.

The code is `victorrdpair.py`, copied unchanged from rustdeskV's `tools/cli/rustdeskv.py`.

## Using a server you run elsewhere

The unattended host now refuses to start without explicit rendezvous and relay endpoints and a valid server public key. The shipped configuration is intentionally empty. Deploy the [RustDeskV private server kit](https://github.com/Victorious93/rustdeskV/tree/master/deploy/private-server) and run its `python3 serverctl.py client-config`. As root, edit `/etc/victorlinux/rustdeskv-relay.conf`: map `id_server` to `rendezvous_server`, copy `relay_server` and `key`, and leave `api_server` empty unless required. Run `victor-rustdeskv relay` to validate, then run setup. Explicit rustdesk.com endpoints are rejected. Existing configured hosts must have valid settings before their next restart; disabling the host remains available.

**Limitation:** the bundled interim stock RustDesk binary can initiate network activity before its post-start IPC policy is applied, and the standalone GUI is not covered by this host gate. This preflight prevents unconfigured unattended host startup; it is not a network egress guarantee. For production, use the verified fork build when available and enforce firewall/VPN egress policy independently. Never put a password or private key in the relay file.

## GUI: autostart and desktop entry

`victor-rustdeskv autostart on` writes `~/.config/autostart/victor-rustdeskv.desktop` (Xfce reads it; the Openbox autostart
script checks for it). `off` removes it. Autostart opens the client window only; it never changes the host policy. GUI builds are
X11; RustDesk's unattended host does not support Wayland [Likely].

## Build and the toggle

| Edition | Default | Leave it out |
|---|---|---|
| Arch | `scripts/build.sh amd gui` and `amd headless` include it | `scripts/build.sh amd gui --no-rustdeskv` or `VICTOR_RUSTDESKV=0` (also for `prepare-sources.sh`) |
| Debian | `sudo debian-edition/build.sh` includes it | `sudo debian-edition/build.sh --no-rustdeskv` or `VICTOR_RUSTDESKV=0` |

Source of the binary (**interim**): `Victorious93/rustdeskV` publishes no release artifacts yet, so both editions pin the upstream
RustDesk **1.5.3** release (the version the fork is based on). It does **not** contain the fork's VictorSuite terminal hand-off.

* Arch: `rustdesk-1.5.3-0-x86_64.pkg.tar.zst`, fetched by `scripts/prepare-sources.sh`, compared with `[checksums] rustdeskv_arch`
  in `.ci/options.ini`, installed offline with `pacman -U --noscriptlet` (the package's own post-install would start its stock
  service). Library dependencies come from the package list.
* Debian: `rustdesk-1.5.3-x86_64.deb`, checked against `RUSTDESKV_DEB_SHA256` in `debian-edition/versions.env` by the
  `0270-rustdeskv` hook. With RustDeskV on, a download or checksum failure **stops** the build.

To switch to the fork's own build, publish a Linux `.pkg.tar.zst` and `.deb` from rustdeskV and change the version, file name and
the two SHA-256 pins; nothing else changes.

## Licence

RustDesk is AGPL-3.0. VictorLinux ships the unmodified upstream release and names its source in `NOTICE`.
