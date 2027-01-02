# VictorLinux on Raspberry Pi

A Raspberry Pi edition built from the [Debian edition](../debian-edition/README.md): Debian 13 (trixie), arm64, with the
Raspberry Pi boot firmware, kernels and Wi-Fi/Bluetooth firmware from Raspberry Pi Ltd's apt archive. Same `victor-*`
tools, Tk Control Center, gateway, fleet coordinator and brand look (#0B0F1A / #00E5FF / #FF2BD6). English only.
No telemetry, no runtime downloads, no bundled models.

> **Status: never booted.** No image from this edition has been started on a Raspberry Pi or in an emulator.
> Support levels below are expectations, not results.

## Support levels

| Board | Profile | Role | Support |
|---|---|---|---|
| Raspberry Pi 5 (4/8/16 GB) | `pi-desktop`, `pi-headless` | AI box: llama.cpp CPU (NEON), gateway, GUI tools | **[Likely]** — never booted |
| Raspberry Pi 4 / 400 (2 GB+) | `pi-desktop`, `pi-headless` | AI box (small models) | **[Likely]** — never booted |
| Raspberry Pi 4 (1 GB) | `pi-headless` | Node (LLM disabled: under 1.8 GiB RAM) | **[Likely]** — never booted |
| Raspberry Pi Zero 2 W (512 MB) | `pi-headless` only | **Node only**: gateway/CLI, Bluetooth/Wi-Fi bridge, mesh node (`victor-mesh`). LLM serving disabled | **[Likely]** — never booted |
| Pi 3 and older, Pi Zero / Zero W (32-bit) | — | Not supported (LLM disabled if it boots at all) | **[Guessing]** may boot the v8 kernel on Pi 3; untested |

Why "node only" on the Zero 2 W: 512 MB RAM cannot hold even a 0.5B model plus the OS with useful context. At every boot
`victor-pi-board.service` reads `/proc/device-tree/model` and RAM and, on a Zero 2 W or any board under ~1.8 GiB, writes
`/run/victor/llm-disabled`; `victor-ctl llama start` then refuses with the reason. The check is per boot, so the same card
moved to a Pi 5 serves models again. **[Certain]** for the code path (unit-tested); **[Likely]** on hardware.

## Profiles

* **`pi-desktop`** (Pi 5/4): Xfce + LightDM autologin, the Debian edition's Tk Control Center (`victor-control`),
  Blueman for Bluetooth, Firefox ESR, phone tools, llama.cpp CPU build. First boot opens the setup screen.
* **`pi-headless`** (Pi 5/4/Zero 2 W): no desktop. `victor-ctl` (gateway/llama service/models/storage), `victor-fleet`,
  `victor-pi`, phone tools. First boot runs a console setup on the screen (tty1), or applies a setup file (below).

Both profiles carry llama.cpp, built from the **same pinned commit as the Debian edition** (`debian-edition/versions.env`)
with `GGML_NATIVE=OFF`: ARM CPU variants selected at runtime (dotprod/fp16 on the Pi 5's Cortex-A76), falling back to a
plain armv8-a NEON build if that commit cannot configure ARM variants. No Vulkan/GPU backend on the Pi. **[Likely]**

### Model suggestion (nothing is downloaded)

`victor-pi status` prints a suggestion; import the GGUF yourself with the Control Center or `victor-ctl model import`.

| Board | Suggestion | Size (Q4_K_M) |
|---|---|---|
| Pi 5, 8 GB+ | Llama 3.2 3B Instruct | ~2.0 GB |
| Pi 5 / Pi 4, 4 GB | Qwen2.5 1.5B Instruct | ~1.0 GB |
| Pi 4, 2 GB | Qwen2.5 0.5B Instruct (ctx 2048) | ~0.4 GB |

Expect a few tokens per second for 1-3B models on a Pi 5 and less on a Pi 4. **[Guessing]** — not measured.

## Wi-Fi and Bluetooth (onboard)

* **Wi-Fi**: `brcmfmac` with Raspberry Pi's `firmware-brcm80211` (43455 for Pi 5/4, 43430/43436 for Zero 2 W; the build
  fails if they are missing). Radios start soft-blocked (Raspberry Pi's `raspberrypi-sys-mods` default) and Wi-Fi is
  unblocked once a **Wi-Fi country** is set; the country is written to `cmdline.txt` (`cfg80211.ieee80211_regdom=`) and
  `/etc/modprobe.d`. Networks are managed by NetworkManager.
* **Bluetooth**: BlueZ + `bluez-firmware` + `pi-bluetooth` (UART attach helpers; `hciuart.service` is enabled if the
  package version still ships it). `bluetoothd` runs but the adapter is **not powered by default** (`AutoEnable=false`,
  rfkill blocked). Turn it on with `victor-pi bluetooth on` (or Blueman on the desktop).

## First-boot setup

There is no default password. The owner account is `victor` (the shared VictorLinux tools expect that login name, so the
setup screens set the **full name** but not a different login — a custom login name is a known limitation).

1. **Desktop:** set the first owner password on tty1 before the desktop starts. The setup window then asks for full name,
   Wi-Fi country, optional Wi-Fi network, optional SSH public keys and an "SSH on now (key-only)" checkbox.
2. **Headless with a screen:** `victor-pi-setup-tui` sets up the owner account and device on tty1 before the login prompt.
3. **Headless without a screen (e.g. Zero 2 W):** copy `victor-firstboot.conf.example` on the FAT boot partition to
   `victor-firstboot.conf` and fill it in. Plain passwords are refused; use `PASSWORD_HASH` from `openssl passwd -6`.
   The file is applied once, then overwritten and deleted. If any line is invalid, nothing is applied and the reason is
   saved in `/var/lib/victorlinux/firstboot-errors.txt`.

Persistence: the root filesystem is a normal ext4 partition, so settings survive reboot. SSH keys are also copied to the
`VICTORDATA` data partition (`secrets/ssh_authorized_keys`) alongside the owner password hash. After reflashing the root
filesystem, approve the drive at the console to restore those credentials. SSH stays **off** unless you turn it on, and then
it is key-only (`victor-priv ssh-enable`).

## Optional hooks (all off by default)

`victor-pi hooks` lists them; `victor-pi hook NAME` runs one. Nothing starts at boot.

| Hook | State | Notes |
|---|---|---|
| `scrcpy` | **Reuses main** | `victor-phone` + the Debian edition's optional scrcpy hook (PR #9). scrcpy may be absent if trixie-backports lacks it for arm64 |
| `phone-keyboard-bt` | **TODO** | Victorious Keyboard as a Bluetooth keyboard/mouse. No VictorLinux pairing tool on main yet and the phone side is not built. Manual today: `victor-pi bluetooth on`, then `bluetoothctl` |
| `hotspot` | **TODO** | No hotspot tool on main yet; NetworkManager is in the image as the intended backend |
| `mesh` | **Reuses main** | `victor-mesh` ([Victorious Mesh](victorious-mesh.md)): join your Headscale, advertises `tag:victorlinux-pi`. tailscale comes from the optional build hook; off by default. Works on the Zero 2 W as a headless mesh node |

TODO hooks print `TODO(name)` and exit 3 without changing anything. When those tools land on main, the dispatcher
(`pi-edition/overlay/usr/local/lib/victorlinux/pi/hooks/run-hook`) should call them instead of duplicating them.


## VictorLinux Server with VictorHub

The optional `pi-server` build targets the Pi 5. It shares the headless Debian 13 base,
first-boot setup and the existing VictorLinux coordinator. VictorHub provides the dock
tools and VictorServer dashboard. This is a software preview with no physical boot claim.

With the build prerequisites below and Git installed, run from the repository root

```sh
sudo ./pi-edition/build.sh --profile pi-server
```

The builder reads a pinned Git commit from [the hub repository](https://github.com/Victorious93/pyra-claw),
checks each allowed file against [its SHA-256 pin](../pi-edition/scripts/victorhub.lock.json),
and records the pin and license in the image. The machine-readable manifest also lists
these pins. No Bookworm installer, MQTT broker, Android pairing endpoint, firewall edits
or time service replacement are added. Existing headless and desktop builds stay independent.

After first boot, use these commands as the local owner

```sh
victorhub status
victorhub web
```

The read-only page at http://127.0.0.1:8788/ can be read by other local users.
Stop it with Ctrl+C. The standalone hardware hub API keeps port 8787. For phone
access over existing trusted SSH, forward loopback port 8788 to the same port.
See [VictorHub owner instructions](https://github.com/Victorious93/pyra-claw/blob/main/docs/VICTORHUB.md)
or the installed /usr/local/lib/victorhub/docs/VICTORHUB.md for the exact tunnel,
manual PC wake and how to disable it. The dashboard cannot issue power commands.

### Four phones and one PC

There is one coordinator per fleet. On its current host only, set VICTOR_FLEET_DIR
to the existing private directory containing admin.sock. Leave ownership and permissions
intact. If the PC still coordinates, do not start another coordinator on the Pi.
The optional status view reads local devices and job counts without moving anything.

```sh
victorhub web --fleet-dir "${VICTOR_FLEET_DIR:?set the existing coordinator directory}"
```

Four paired devices is still the default. To admit a fifth worker, as the coordinator
owner with the correct state directory selected, run `victor-fleet config --max-devices 5`
and restart the coordinator when idle. Pair each worker separately. Five is a shared
limit, not a reservation by hardware type. Restoring `--max-devices 4` and restarting
limits future enrollments without revoking existing workers. Device numbering on the
dashboard is temporary and must never be used to select a charging port.

### Acceptance and rollback

1. Verify the artifact checksum, keep its manifest and test only on spare media. Confirm
   the owner login, network, persistence and restart. Check that no hub listener starts.
2. Test status with no coordinator and with a disposable local coordinator. Check pause,
   disconnect, reconnect and revoke. Never copy live credentials or an active SQLite database.
3. Only after configuring one owner-approved Ethernet target, test a manual wake. Confirm
   the correct authenticated worker and its capabilities before any job. Automatic wake,
   dispatch, power switching and sleep policy are future work.
4. Stop the viewer and remove the optional wake target to disable those functions.
   Return to the original boot medium and coordinator for rollback. This profile never
   migrates the existing queue.

## Planned Pi 5 always-on Fleet hub (Pyra Claw)

**The integrated profile is available in source. Always-on dispatch remains planned.** Owner objective: keep the PC asleep or shut down when it is not needed, while retaining an always-available private Fleet entry point. Use this existing arm64 edition, not a new OS/repository. Use the headless `pi-server` profile for the dock and keep `pi-desktop` optional. Nothing in this plan enables power control, remote access, installs packages, or changes the existing PC-based coordinator.

### Ownership and existing pieces

| Role | Existing project / boundary |
|---|---|
| Pi 5 always-on hub | VictorLinux Pi edition: existing gateway, coordinator, durable SQLite task state, worker leases and receipts, small CPU inference when the owner selects a compatible model |
| Optional hardware/power service | [Pyra Claw](https://github.com/Victorious93/Pyra-Claw): existing hub, Wake-on-LAN, ESP32 and charging schedules; not an AI job scheduler |
| On-demand PC | Existing [Linux worker](../fleet/docs/LINUX_WORKER.md) on a separately enrolled installed OS; GPU inference, coding/harness jobs and Night School training only within existing scopes |
| Private remote transport | [Victorious Mesh](victorious-mesh.md), owner-selected private endpoint; avoid routing through a server that turns off with the PC |
| Phone clients | DroidCommand-AI (paired chat, voice and policy), VictorBots (bot proposals and job progress), VictorSuite (terminal/coding handoff), RustDeskV (separately approved desktop access after the PC is online), VictorSMS (owner-reviewed messaging, no power or SMS approval inheritance) |
| Provisioning | Existing image build/first boot; reuse Victorious Flash's explicit target and verified-image workflow if extended to this image, not its separate Raspberry Pi OS server image as a substitute |

One active coordinator remains the task authority. The current default is the PC. The new opt-in topology makes the Pi that authority and the PC a worker, but requires explicit backup, migration/re-enrollment and reconciliation first; do not copy a live credential/SQLite store into a second active coordinator, or silently move a user's existing queues. If the private network is offline, local approved tasks may still run; remote clients must see unavailable/unknown, not a false success.

### Implementation order and gates

- [x] Add an opt-in server image recipe, pin the minimal VictorHub code, check the local dashboard in the image build and keep the wake-only command separate.
- [ ] **H0: Pi base acceptance.** Build the exact headless image with checksum and manifest. Test boot on a spare card/drive, first boot, persistent data, network, temperature/storage status and reboot on a real Pi 5 before calling it working. Keep the owner's current card/install unchanged. Verify the gateway and coordinator in isolated fixtures, then local read-only requests.
- [ ] **H1: Optional Pyra package/preflight.** The current Pyra installer targets Pi OS Bookworm, whereas this edition is Debian Trixie; it can install packages, replace the time service, enable MQTT and change firewall rules. Do not run it wholesale at first boot. Pin and review the Pyra source/dependencies and license; test an isolated unprivileged service on arm64/Trixie, with independent config/credential storage and explicit enable/disable. Keep automatic downloads, broad firewall changes, default auth tokens, public MQTT/HTTP and query-string bearer logging out of the integrated path. Use a local-only wake adapter, independent wake-only capability and owner-selected target, not a general command proxy or the full hub/admin token. ESP32 is optional for ordinary LAN wake.
- [ ] **H2: Readiness and durable wake handoff.** Reuse the existing task scheduler and Linux worker. A scoped approved job requiring the PC may enter a bounded waiting-for-worker state under an explicit owner-enabled wake policy. Pyra's wake receipt only means the packet was requested/sent, not that the PC is running. Wait for the paired worker's authenticated fresh readiness/capabilities and existing job lease before dispatch; no raw shell or model calls from Pyra. Coalesce concurrent wake requests by target, bound attempts/timeouts, honor stop/revoke, keep jobs durable on hub restart, and never use an ambiguous receipt to repeat side effects. Test unavailable PC, failed wake, wrong/expired worker, duplicate requests, cancellation and resumed leases with fakes before hardware.
- [ ] **H3: Real private PC acceptance.** Use a wired LAN and independently confirm BIOS/NIC/OS Wake-on-LAN support from each intended sleep/off state; no firmware changes or PC power toggles without owner setup. One synthetic owner-approved checksum job through the Pi to the real PC, correlated completion and revocation denial. Test away-from-home over the selected private mesh; no public port forwarding. Repeat private voice and RustDeskV sessions separately; neither is proof of compute readiness.
- [ ] **H4: Optional energy policy.** Default off. Add graceful PC sleep/shutdown only on explicit owner enrollment and configured idle delay, after the worker/OS confirms no active leases, queued PC work, training, remote session, unsaved work/inhibitor or unknown activity. New work cancels the countdown; ambiguous state leaves the PC on. Do not use the Pyra power-pulse or ESP32 charge/power commands as automatic shutdown/reset. No physical cut, relay or pulse fallback. Verify failure and interruption cases, then one real wake–job–idle–sleep–wake cycle with owner authorization.
- [ ] **H5: Client/status UI.** Reuse the existing Fleet device/job status and Pyra app; show Pi reachable, PC waiting/waking/ready/unknown, queue, approval and idle policy. DroidCommand and VictorBots may request jobs, not gain general power permission; VictorSuite and RustDeskV remain optional clients. Add local model selection/benchmarks only after small-model RAM/latency/thermal measurements. Defer extra home automation/charging schedules until the core cycle is verified.

The first deployable target is the Pi itself plus a single physical PC and one synthetic job, with rollback to the existing PC coordinator. No new control plane, additional subscriptions, cloud fallback, real message sends, or model training are needed to prove this topology.


## Build

```bash
sudo apt install mmdebstrap e2fsprogs dosfstools mtools fdisk xz-utils gnupg   # + qemu-user-static binfmt-support on x86-64
sudo ./pi-edition/build.sh --profile pi-headless [--no-llama] [--workdir DIR] [--out DIR]
xz -dc out/pi/VictorLinux-pi-*.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress   # check sdX first
```

* Sources (BUILD time only): Debian mirrors from `debian-edition/versions.env`; Raspberry Pi archive
  `https://archive.raspberrypi.com/debian trixie main`, signing key `keys/raspberrypi-archive.asc` (fingerprint
  `CF8A 1AF5 02A2 AA2D 763B AE7E 82B1 2992 7FA3 303E`, checked before use). An apt pin lets that archive supply only
  `raspi-firmware`, the `linux-image-rpi-*` kernels, `firmware-brcm80211`, `bluez-firmware`, `pi-bluetooth`,
  `raspi-utils`, `raspberrypi-sys-mods`, `raspi-config`, `rpi-eeprom` and their Pi-only dependencies.
* Image layout (MBR): p1 FAT32 `bootfs` 512 MiB (`/boot/firmware`), p2 ext4 `rootfs`, p3 ext4 `VICTORDATA` (256 MiB,
  grown to fill the card on first boot by `victor-pi-grow-data`). Built without loop devices (`mke2fs -d`, `mcopy`).
  The image is plain ext4. `victor-pi-grow-data` resizes partition 3 only while it is still an ext4 filesystem labelled `VICTORDATA`, so leave it unencrypted until that first boot has grown it. After that, `victor-ctl storage encrypt-existing` can encrypt it if you confirm the device and it has free space. With no LUKS `VICTORDATA` attached, the boot passphrase prompt does nothing.
* Policy changes vs. Raspberry Pi OS: `sshswitch` (SSH via a file on the boot partition), `rpi-resize` and automatic
  `rpi-eeprom-update` are masked. Update the EEPROM yourself with `sudo rpi-eeprom-update -a` when you choose to.
* Kernels: `kernel_2712.img` (Pi 5, 16K pages) and `kernel8.img` (Pi 4/Zero 2 W) are both installed; the firmware picks.
  If a later `raspi-firmware` upgrade on the device rewrites `config.txt`/`cmdline.txt`, re-check the root `PARTUUID`
  and Wi-Fi country. **[Guessing]** whether it does.

### CI

[`.github/workflows/pi-image.yml`](../.github/workflows/pi-image.yml): static checks and tests on every relevant PR;
`pi-headless` and `pi-desktop` image builds on PRs touching the Pi edition, on GitHub's native arm64 runner (`ubuntu-24.04-arm`); any
profile via **Run workflow** (`--no-llama`, or an x86-64 runner with qemu-user-static, which is much slower).
Artifacts are CI outputs, not a release.

## Implemented vs built vs tested

* **Implemented:** everything above.
* **Unit-tested (locally and in CI):** board classification, model suggestion, Wi-Fi country cmdline editing, first-boot
  file parsing/rejection, NetworkManager keyfile, package lists and profiles, apt pin coverage, archive key fingerprint,
  shared-part reuse, unit/file references, no secrets/telemetry/runtime downloads, brand colors, sudoers rule, TODO hooks,
  the `llm-disabled` guard in the shared llama service, shellcheck, and image partition layout (when mtools/sfdisk exist).
* **Built:** only in CI (see the PR checks). Not built locally.
* **Never done:** booting on any Pi, Wi-Fi association, Bluetooth pairing, first-boot screens on a real display, data
  partition growth on a real card, llama.cpp speed on a Pi.

## Licenses

Raspberry Pi firmware, kernels and `pi-bluetooth` come from Raspberry Pi Ltd's archive under their own licenses
(including redistributable binary firmware); see each package's `/usr/share/doc/*/copyright` in the image.

## VictorKVM and Phone Rack

Planned extension of H0–H5. Keep standalone boot and the existing coordinator default. The [Pyra Claw setup image](https://github.com/Victorious93/pyra-claw/blob/main/images/README.md) uses Bookworm. Validate packaging, network services and rollback separately on VictorLinux before offering co-installation.

- [ ] Add **Remote Access & VictorKVM** to Control Center. Discover paired devices, verify Home and Portable profiles through QR or manual fingerprint comparison, and show power, network path, storage, temperature, software versions and service health separately. Make updates explicit with rollback.
- [ ] Connect to the approved RustDeskV desktop or open a separately authorized hardware console. Show missing capture hardware, unavailable network and pending approval distinctly. Provide stop and revoke controls.
- [ ] Offer verified read-only PC boot media, explicit eject and recovery diagnostics. Keep image selection separate from boot order and require local confirmation for disk writes. Coordinate image validation with Victorious Flash.
- [ ] Prototype **VictorLinux KVM** as a minimal headless Zero 2 W profile. Measure boot time, RAM, temperatures and relay plus video load. Offer a separate console-only mode if combined service performance fails. Keep this distinct from Pi 5 hub and PC recovery images.
- [ ] Mirror Pyra Claw's Phone Rack for three to four paired Android devices. Reuse existing phone controls, separate worker status from screen access and measure up to three concurrent views. Delegate selected folders to File-Manager and terminal sessions to VictorSuite with independent permission checks.
- [ ] Test a phone requesting PC inference while the desktop sleeps. Pyra Claw wakes it, VictorLinux confirms worker and model readiness, then starts the job once. Desktop viewing is optional. Verify cancellation, power loss, offline operation, revocation and an active job blocking shutdown.

[Portable console and integration boundaries](https://github.com/Victorious93/VictorKVM/blob/main/ROADMAP.md)
