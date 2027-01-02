<div align="center">

<img src="docs/assets/victorlinux-banner.png" alt="VictorLinux: Private AI. Boot anywhere." width="1280" />

# VictorLinux

**A portable, private AI workstation. Boot from a USB stick, keep your files on the drives you already own.**

Works on its own; fleet integration (droidcommand-AI) is optional

<p>
  <a href="https://github.com/Victorious93/VictorLinux/releases"><img src="https://img.shields.io/badge/Release-none_yet-00E5FF?style=flat-square&labelColor=0B0F1A" alt="Release: none yet" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-FF2BD6?style=flat-square&labelColor=0B0F1A" alt="MIT license" /></a>
  <a href="https://github.com/Victorious93/VictorLinux/actions/workflows/validate.yml"><img src="https://img.shields.io/github/actions/workflow/status/Victorious93/VictorLinux/validate.yml?style=flat-square&label=Validate&labelColor=0B0F1A&color=00E5FF" alt="Validate CI" /></a>
  <a href="https://victorious-framework.pages.dev"><img src="https://img.shields.io/badge/Fleet-Victorious_Framework-FF2BD6?style=flat-square&labelColor=0B0F1A" alt="Victorious Framework fleet" /></a>
</p>

</div>

VictorLinux is designed to boot a PC from a USB drive, or from an ISO exposed by [Victorious Flash](https://github.com/Victorious93/victorious-flash) on a supported rooted Android phone. See the [hardware boot checklist](docs/BOOT_CHECKLIST.md) for what is not yet verified.
Inference runs on the **PC's** hardware, with no telemetry, no automatic downloads and no cloud fallback.

**One project, two repos:** VictorLinux is the OS and fleet coordinator side, and [VictorHub](https://github.com/Victorious93/pyra-claw) (formerly PyraClaw) is the Pi 5 hub and hardware side. Each works alone; together they are one Victorious Framework project.

[Storage](#use-the-storage-you-already-own) · [Install](#install--download) · [Build](#build-from-source) · [Editions](#choose-an-edition) · [Boot media](#boot-media) · [Capacity & filesystems](#capacity-and-filesystems) · [Troubleshooting](#troubleshooting) · [Fleet status](#fleet-what-works-today) · [Manual](docs/MANUAL.md) · [Docs](#documentation) · [Status](#status-and-testing)

## Fleet: what works today

Fleet is optional and stays off until you enable it. VictorLinux still works as a standalone workstation.

| Area | Verified today | What remains |
|---|---|---|
| [Agent harness](fleet/docs/AGENT_GATEWAY.md) | Real Codex and Claude Code passed an [owner-approved synthetic checksum test](https://github.com/Victorious93/VictorLinux/actions/runs/50444977620) against one local test coordinator with a simulated worker. | Repeat on the home PC with an authorized paired worker. |
| [VictorRoute model preview](fleet/docs/LINUX_WORKER.md#victorroute-preview) | Recommends eligible model and worker pairs from supplied benchmark results and explains exclusions. The preview does not start jobs or send prompts. | Verify the recommendation with measurements from paired hardware. |
| [Training Center status](fleet/experiments/TRAINING_RECEIPT.md) | The read-only synthetic status format is merged and tested on Linux. | Phone monitoring, starting and stopping real training, and model activation are not verified. |

The scheduler numbers each assignment from the latest retained attempt, so reassigning an unstarted job cannot reuse a prior fence. Local synthetic SQLite regression passed; CI and physical-worker acceptance are separate.

The VictorBots → DroidCommand → VictorSMS draft-and-decline test is still pending on an isolated device. CI images and synthetic tests are not a public ISO release or proof of physical-device operation.

## Development handoff

Contributors and coding agents: see [VictorLinux remaining work](docs/VICTORLINUX_REMAINING_WORK.md) for the prioritized completion backlog, merged baseline, distributed AI and development-worker milestones, installed-OS acceptance, release gates and remaining physical tests.

## VictorLinux Server for the Pi 5

The optional [pi-server profile with VictorHub](docs/raspberry-pi.md#victorlinux-server-with-victorhub) packages a local VictorServer dashboard and manual PC wake. The existing coordinator can accept four paired phones and one PC after explicit configuration. Standard profiles retain their defaults. No power command or remote listener starts on boot. Pi boot and end-to-end hardware testing are pending.

## Pi Zero 2 W terminal preview

[VictorLinux Nano](nano/README.md) adds an optional Linux USB launcher and a manual SSH client for Linux or VictorSuite. Both request the same tmux session on a separately configured Pi. Hardware validation is pending.

## Portable PC nodes and permanent-install preparation

See [PC node setup and installed-system roadmap](docs/pc-node.md). The `victor-node` command wraps the existing owner-authorized Mesh and RustDeskV tools; `victor-install-check` is read-only disk inventory, not an installer. No automatic boot-time remote enrollment or installed OS is claimed.

## Features

| | |
|---|---|
| **Private local AI** | llama.cpp with CPU and Vulkan builds (optional NVIDIA CUDA / HIP), automatic backend, GPU offload and context sizing from the hardware you actually booted |
| **Models you already have** | GGUF models used **in place** from any drive, including read-only drives and complete split sets; offline model advisor; [model library](docs/model-library.md) with background SHA-256 integrity checks, remembered per-model settings and "worked on this PC" history |
| **Any drive, any size** | Storage chosen by detected capacity and capability. USB, internal SATA/NVMe, external SSD/HDD and SD cards, simultaneously; boot-media preparation for multi-terabyte drives |
| **Control Center** | Local web UI in the VictorLinux palette (#0B0F1A, cyan #00E5FF, magenta #FF2BD6) with a live status dashboard (model, backend, API, storage, RAM/VRAM), a Privacy tab that counts non-loopback destinations since boot, keyboard navigation and responsive layout, plus CLI: `victor-open`, `victor-storage`, `victor-hardware`, `victor-diag`, `victor-diag privacy` |
| **Setup Buddy** | Toggleable, standalone offline walkthrough in the Arch Control Center (off by default, `127.0.0.1` only) for setting up VictorLinux itself: PC and hardware checks, GPU driver with Vulkan and ROCm, the llama.cpp runtime, choosing a local model, and a self-test. PASS/WARNING/FAIL checks, with a failed ROCm check shown as a WARNING when Vulkan and the model test pass; explicit confirmation before any model import or download; local `llama.cpp` Q&A with deterministic offline fallback ([Setup Buddy docs](docs/SETUP_BUDDY.md)) |
| **Optional API** | Authenticated OpenAI-compatible endpoint for DroidCommand-AI, VictorSuite, [Victorious Browser](https://github.com/Victorious93/victorious-browser); the admin UI never leaves `127.0.0.1` |
| **Model Link** | Paired phones use this PC's local models as if they were on the phone, over pinned HTTPS or your own Victorious Mesh, never the public internet and never a cloud relay. Per-device model allowlist, network scope, rate limit, optional concurrency and token budget, pause and revoke in the **Linked devices** tab ([notes and client contract](docs/model-link.md)). Simulated phones only so far |
| **Phone Boost** | The reverse of Model Link: a paired phone running a small local model can answer prompts from this PC for one chosen model, off by default and opted in per phone, over Victorious Mesh or pinned HTTPS on the LAN. Simulated phones only; any benefit is unmeasured ([notes](docs/PHONE_BOOST.md)). |
| **Continuity** | Control Center **Continuity** tab for Victorious Continuity directional grants. Sharing is off by default: while it is off, the PC works standalone, stays local-only and uses no cloud relay. You can grant a paired peer a direction (phone to PC, PC to phone, or phone to phone) and a capability (files, sms, clipboard, notifications, tabs, documents, workspace) with an expiry. Active grants can be revoked, including **Revoke peer**, and both ask for confirmation. The tab also lists outstanding Continuity requests and a redacted decision log. |
| **Fleet** | Optional coordination of enrolled Linux workers and 3–4 phones ([fleet integration](docs/fleet-integration.md)); off until you turn it on. Mesh peers are network-only |
| **Phone mirroring** | Optional **VictorLinux Phone** Tk app (`victor-phone-gui`) on GUI builds, plus `victor-phone-headless` (adb/scrcpy CLI) on every profile, to mirror and control a USB-connected Android phone, with audio and recording. The image still builds if scrcpy is missing ([notes](docs/phone-mirroring.md)) |
| **Phone as keyboard** | Optional Bluetooth pairing and a Wi-Fi input service so [Victorious Keyboard](https://github.com/Victorious93/Victorious-Keyboard) can type and move the pointer on this PC. Both stay off until you turn them on. USB HID from the phone needs no PC software ([notes](docs/phone-as-keyboard.md), [protocol](docs/VICTOR_INPUT_PROTOCOL.md)) |
| **Victorious Mesh** | Optional: join your own Headscale, or official Tailscale as a second choice, with standard tailscale (off by default) from the Control Center or `victor-mesh` on headless and Pi builds. The default server choice stays **My Headscale server**. Exit node, Wake-on-LAN, Taildrop, SSH over the mesh only, and a read-only file share on port 8090 that the [Victorious Mesh](https://github.com/Victorious93/victorious-mesh) app can open ([notes](docs/victorious-mesh.md)) |
| **VictorCLI** | Debian edition: [VictorCLI](https://github.com/Victorious93/VictorCLI) (`victor`, `vl`), a terminal coding assistant, is built in from a pinned, checksummed release `.deb`. It talks to the built-in AI runtime on `127.0.0.1` through its Ollama-style routes, so no Ollama is installed and no model is bundled (bring your own GGUF). Set `VICTOR_PORT` to use another local Ollama instead. While remote access is on, the built-in runtime needs a key that VictorCLI can't send, so it won't answer VictorCLI then. VictorCLI has no license chosen yet. Not tested on hardware |
| **RustDeskV remote access** | RustDeskV is built into the Arch headless and gui images and the Debian edition: full client on GUI builds, an unattended host on all. The host stays off until you choose a password (`victor-rustdeskv setup`; there is no default), uses permanent-password access only, and needs your own server (public RustDesk servers are refused). VictorLinux can be that server: `victor-rustdeskv server on` (mesh devices) or `server on lan` (home network), off by default, never reachable from the internet, not yet tried with real devices. Leave it out with `--no-rustdeskv` ([notes](docs/rustdeskv.md)) |
| **Pi servers** | Debian edition: a **Pi servers** tab in the Tk Control Center with a **Set up a Pi server** button, and an optional prompt when you insert an SD card (`victor-pi-card-watch`, on by default, only asks, turn it off in the tab). Both open [Victorious Flash](https://github.com/Victorious93/victorious-flash) in its Pi server mode, which writes Raspberry Pi OS with first-boot setup files for a WireGuard VPN and/or Headscale server; the typed card name and Flash's signature checks still apply. A second button, **RustDesk server on a Pi Zero**, opens Flash with a private RustDesk server preselected for a Pi Zero (Zero W and Pi 1 too); a Zero without Wi-Fi needs a USB Ethernet or Wi-Fi adapter, and it needs a Victorious Flash build that has this option. VictorLinux never erases a card itself, and works fully without Flash (the tab then says how to get it). A Raspberry Pi plugged into this PC by USB cable (gadget mode) is noticed too: **Finish a Pi on the USB cable** (or the prompt) opens DHCP and DNS in the firewall for that cable only (`victor-priv pi-usb-fw`, closed again when the Pi is unplugged) and opens Flash on its Finish step, where you share this PC's internet with the Pi so it can set itself up without Wi-Fi. The WireGuard configs Flash makes can be imported in the **VPN** tab. Victorious Flash is not shipped in the image yet (it has no release). Not tested on hardware |

## Task adapters and signed model packages

VictorLinux can prepare **task adapters**: small LoRA adapters trained for one named job, such as `sms-reply`, `urgency` or `file-category`, on top of one shared base model. The idea is that a phone keeps one base model loaded and swaps a small adapter per task. This is phase 1 of the fleet small-model plan. It builds on the owner-local pipeline in [docs/SMALL_LLM_FINETUNING.md](docs/SMALL_LLM_FINETUNING.md). Full notes: [docs/TASK_ADAPTERS.md](docs/TASK_ADAPTERS.md).

- **Shared base model:** Qwen3 0.6B or Qwen3 0.8B (both Apache-2.0). The choice stays open until a phone test picks one. Nothing is downloaded by this pipeline. Only `Apache-2.0`, `MIT` and `BSD-3-Clause` packages are accepted.
- **Commands:** `victor-finetune adapter tasks`, `victor-finetune adapter config`, and `victor-finetune adapter build`. On the Debian edition the same verbs are under `victor-ctl finetune`.
- **Dry-run:** `--dry-run` needs no GPU, no trainer and no downloads. It checks the dataset with the existing secret lint, writes a training receipt, and writes a small synthetic adapter package marked `synthetic: true`.
- **Signed packages:** the package format is `victorious-model-package` v1 (`manifest.json` plus the adapter file). `victor-finetune package sign` and `victor-finetune package validate` use Ed25519 signatures through the local `openssl` tool. Signing keys stay outside the repository. Unsigned packages are refused unless `--allow-unsigned` is given.
- **Not tested yet:** GPU or ROCm training of a real adapter, loading or hot-swapping an adapter on a phone, and which base model is better on the phones. Host tests live in `tests/test_task_adapter.py`.

## Screenshots

<p align="center"><img src="docs/media/control-center-dashboard.png" alt="Control Center dashboard: status tiles for model, backend, API, storage, RAM and VRAM, rendered by the UI test from the source checkout (no GPU, no root helper)" width="860"></p>

<p align="center">
  <img src="docs/media/storage-overview.svg" alt="USB stick for boot and state, internal SSD for documents, existing 2 TB external drive for models, downloads and backups" width="860" />
</p>

![Control Center Storage tab, rendered by the UI test with sample drive data](docs/media/storage-tab.png)

*Real Control Center rendered by `tests/browser_ui.js` with fixture data (no physical drives). The two banners at the top come from the test harness having no real storage state.*

## Install / download

**No VictorLinux release has been published**, so there is no ISO to download from [GitHub Releases](https://github.com/Victorious93/VictorLinux/releases).
The [Arch ISO workflow](https://github.com/Victorious93/VictorLinux/actions/workflows/build-iso.yml) builds on pull requests touching Arch image files and accepts manual runs for a specific profile.
The Debian edition can be built in CI when `debian-edition/` changes ([Debian ISO workflow](https://github.com/Victorious93/VictorLinux/actions/workflows/debian-iso.yml)); those outputs are CI artifacts, not a release, and no ISO of this revision has been booted on real hardware.

Once you have an ISO, prepare a boot stick (this **erases** the target; read [boot media](docs/usb.md) first):

```sh
sudo scripts/make-usb.sh list
sudo scripts/make-usb.sh plan  --iso out/EXACT-victorlinux-image.iso --device /dev/sdX
# Only after checking the plan and backing up the target:
sudo scripts/make-usb.sh write --iso out/EXACT-victorlinux-image.iso --device /dev/sdX --confirm-serial ACTUAL_SERIAL
```

Later OS updates keep your data partition: `sudo scripts/make-usb.sh update ...` (see [boot media](docs/usb.md#updating-the-os-without-touching-your-data)).

Boot the PC from the stick (firmware boot menu), run `victor-open`, choose storage, import or select a GGUF model, and press **Start**.

## Build from source

Building needs internet at build time; the resulting image runs offline. Details: [docs/build.md](docs/build.md).

```sh
scripts/build.sh amd gui          # out/victorlinux-*.iso + checksum, manifest, package list, build log
scripts/build.sh universal gui    # alias of cuda: adds the NVIDIA stack (supported generations follow that driver)
```

Debian edition: see [debian-edition/README.md](debian-edition/README.md) (spare-disk installer v1: [INSTALL_TO_DISK.md](debian-edition/docs/INSTALL_TO_DISK.md)). Raspberry Pi edition (arm64, Pi 5/4 and Zero 2 W headless; never booted): see [docs/raspberry-pi.md](docs/raspberry-pi.md). Planned: [always-on Pi 5 hub with optional Pyra Claw and on-demand PC worker](docs/raspberry-pi.md#planned-pi-5-always-on-fleet-hub-pyra-claw); no physical acceptance yet.

## Choose an edition

| | Arch edition (repository root) | [Debian edition](debian-edition/README.md) |
|---|---|---|
| Desktop | Openbox + local web Control Center | Xfce + Tk Control Center |
| Appearance | Brand palette (#0B0F1A / #00E5FF / #FF2BD6) in the web Control Center, Openbox root and Konsole; dark GTK | Same palette in the Tk Control Center (status strip), Xfce desktop, terminal and greeter |
| Inference | Separate CPU/Vulkan builds; optional NVIDIA CUDA and HIP | CPU + Vulkan; optional NVIDIA driver profile |
| Launch | `victor-open` | `victor-control` |
| Multi-drive storage destinations | **Yes** (this page) | Not yet: keeps its own `VICTORDATA` layout |
| Boot-media tool | `scripts/make-usb.sh` (MBR ≤ 2 TiB, GPT beyond) | `debian-edition/scripts/provision-usb.py` (Ventoy; `update`/`verify` copy ISOs only; not re-tested for multi-TB) |
| Variants | GUI, headless, empty | GUI; headless is on the [roadmap](debian-edition/docs/ROADMAP.md) |

The editions can recognise the same data-partition label but have **different configuration and chat layouts**, and do not migrate each other's settings.

## Use the storage you already own

Boot from a **USB flash drive**, keep documents on the PC's **internal SSD**, and put models, downloads and backups on your **existing 2 TB external drive**, all at once.
The data drives do **not** need VictorLinux on them, a special label or a dedicated format. Their contents are preserved. Picking a folder only creates the folder you name; it never formats,
repartitions, relabels, re-owns or erases anything.

```sh
victor-storage list                                                       # every internal, external, USB and SD volume
victor-storage use models    "Seagate 2TB" --folder "LLM library"          # external drive: models used in place
victor-storage use documents <UUID-of-internal-SSD> --folder "Documents"   # internal SSD
victor-storage use backups   "Seagate 2TB" --folder Backups
victor-storage status                                                     # what is active, persistent or temporary
```

Reconnect later in any port or order and the choices come back: drives are remembered by **filesystem UUID**, never `/dev/sdX`.
The same screen is in the Control Center's **Storage** tab (same code behind both).

| | What it holds | Where it lives | How you choose it |
|---|---|---|---|
| **Boot media** | read-only OS image | USB stick, or a phone exposing the ISO | [`scripts/make-usb.sh`](docs/usb.md) (erases the target) |
| **Persistent application state** | settings, chats, API-key hash, TLS key, logs | one ext4/btrfs/xfs volume, normally `VICTORDATA` on the stick | automatic by label, or `victor-storage state DRIVE` |
| **Model libraries** | GGUF files, split sets | any supported volume, used in place, read-only is fine | `victor-storage use models DRIVE --folder DIR [--read-only]` |
| **Ordinary file destinations** | documents, downloads, outputs, backups | any supported writable volume | `victor-storage use documents\|downloads\|outputs\|backups DRIVE …` |

If a chosen drive is unplugged, saving to it **stops with an explanation**: nothing is silently written to RAM or another disk. Duplicate UUIDs or labels are reported, never guessed.
FAT32 refuses single files of 4 GiB or more *before* a copy starts. Details, behaviour table and limits: **[docs/storage.md](docs/storage.md)**.

**Optional remote storage:** the Storage tab can attach SMB, NFS, SSHFS, WebDAV or cloud (rclone) locations as file destinations. It is off by default, credentials stay in a local owner-only file, and remotes are never used for AI inference or as a model fallback. See [docs/remote-storage.md](docs/remote-storage.md).

## Boot media

| Method | Status |
|---|---|
| **USB stick, raw hybrid image + `VICTORDATA`** (`make-usb.sh`, default; `--encrypt` makes the new data partition LUKS2) | UEFI + BIOS; layout planner and GPT path tested on loop devices and in QEMU with a generic test image; the VictorLinux ISO on real hardware is **not** verified |
| **USB stick written by [Victorious Flash](https://github.com/Victorious93/victorious-flash)** (desktop or Android OTG) | Raw ISO write only; Flash does **not** create `VICTORDATA` and does not support targets above 2 TiB. Use the native VictorLinux media tool for persistent boot media ([comparison](docs/BOOT_CHECKLIST.md#victorious-flash-writing-a-stick-or-booting-from-a-phone)). |
| **Phone as read-only boot medium** (rooted Android, USB gadget) | Unchanged. Persistence comes from a **separate** writable drive; any ext4/btrfs/xfs volume can be the state drive |
| **External drive not reported as USB** (`make-usb.sh --allow-non-usb-external`) | Opt-in plus a second confirmation `--confirm-external 'EXTERNAL SERIAL'`; system, boot and mounted disks stay refused ([details](docs/usb.md#external-drives-that-do-not-report-usb-transport)) |
| Ventoy (`--layout ventoy`) | Optional. An earlier UEFI boot failure with this ISO is **unresolved** |
| **[RustDesk stick](rustdesk-stick/README.md)** (separate small image, not VictorLinux itself) | Boots a PC into its own Linux with RustDesk remote access on. CI boots it in QEMU (UEFI Secure Boot and BIOS); **not** tried on a real PC |
| Flash's no-root HTTP/EFI path | Ubuntu/casper only; **not supported** for VictorLinux |

Phone gadget mode (phone is the USB *device*) and OTG (phone is the USB *host*) cannot both use one port. Keep the phone connected until the PC has shut down.

## Capacity and filesystems

**Minimum drive** = image + 2 GiB data + 1 GiB reserve (both adjustable). For a ~1.8 GiB image that is about **4.8 GiB**, so a nominal 4 GB stick is refused. `plan` prints the exact figure for your ISO.
Sizes come from the measured device, not the label; there is no 64/128 GB table and no upper limit in the planner.

| Marketed | Table | Data partition (1.8 GiB image) |
|---|---|---|
| 8 GB | MBR | 4.7 GiB |
| 64 GB | MBR | 56.8 GiB |
| 128 GB | MBR | 116.5 GiB |
| 1 TB / 2 TB | MBR | 928.6 GiB / 1,859.9 GiB |
| 4 TB / 8 TB / 16 TB | **GPT** | 3,722.5 / 7,447.8 / 14,898.4 GiB |

Above 2 TiB the MBR's 32-bit fields cannot describe the drive, so the tool builds a **GPT that keeps the image's own boot structures** (it does not blindly convert them), validates everything before erasing,
refuses 4Kn media for boot (512e is fine) and verifies the image payload afterwards. Use `--data-gib N` to keep the rest unallocated. See [docs/usb.md](docs/usb.md).

| Filesystem | Models & files | App state | Notes |
|---|---|---|---|
| ext4, Btrfs, XFS | ✅ | ✅ | Btrfs/XFS existing behaviour retained |
| exFAT | ✅ | ❌ | no Unix permissions |
| NTFS | ✅ | ❌ | read-only if Windows left it hibernated or unclean; never forced |
| FAT32 | ⚠️ files < 4 GiB | ❌ | per-file limit; a large drive can still be unable to hold a large model |
| LUKS1 / LUKS2 | ✅ the filesystem inside, after you unlock it | ❌ | `victor-storage unlock` or the Encrypted drives tab. Passphrase on stdin or a key file. Closed on shutdown. |
| BitLocker | locked | – | listed only; unlock it in Windows first |

Support for exFAT, NTFS, FAT32, Btrfs and XFS relies on the stock kernel and packaged tools and was **not run** in the development sandbox (only ext4 could be mounted): see the [test report](docs/2026-11-15-storage-testing.md). LUKS unlock is covered by loopback images in CI (`tests/test_luks_loop.py`). That is not a physical-drive test.

## Hardware adaptation and models

At every model start the PC measures itself: [hardware and model selection](docs/hardware-and-models.md) (memory pools, automatic context, threads, GPU layers, ranked local models, estimates versus verified generation, atomic split-GGUF import).
Try `victor-hardware`, or *Check this PC & suggest models* in the Control Center. [`victor-check` / *Full PC check*](docs/check-this-pc.md) explains a CPU fallback with concrete fixes, runs a short speed test on the loaded model and saves a hardware profile. A software Vulkan renderer is reported as CPU fallback; estimates are not promises that a model fits.
[Ask your documents](docs/doc-chat.md) answers questions from folders you choose, fully offline, with cited passages (Control Center *Documents* tab, `victor-ctl docs` on Debian).
[Vision chat](docs/vision-chat.md) sends a picture you attach (or paste, in the Arch web Control Center) to a local multimodal GGUF and an mmproj file already on your drives. Nothing is downloaded.
[Small-LLM fine-tuning](docs/SMALL_LLM_FINETUNING.md) validates a local JSONL dataset, applies 16 GB ROCm LoRA/QLoRA presets, writes a TRAINING_RECEIPT v1 log, and registers an exported GGUF without promoting it. Not tried on a physical RX 6800 XT.
[Storage health and encrypted backups](docs/storage-health-backups.md): free-space and read-only SMART warnings with fixes, passphrase-encrypted backups of settings and chats (secrets only if you opt in), and a verified two-step restore.
[API keys and phone pairing](docs/api-keys-and-pairing.md): one named key per app with optional expiry and per-minute limit, a usage log without keys or content, instant revoke, and an opt-in *Pair phone* QR that carries a single-use token, never a key (Arch edition).
**Model picker fit and benchmark (Arch Control Center):** on the *Models* tab, each local GGUF in the model picker is labelled **Fits**, **Tight** or **Won't fit (would spill to CPU / swap)**. The label compares the estimated memory need (file size + KV cache for the chosen context + overhead) with available RAM, or with free VRAM when a GPU backend with dedicated memory is selected. A model that won't fit shows a warning before it is loaded, and you can still load it. **Benchmark selected model (local tokens/sec)** runs one short llama-bench on the selected model only when you press it, shows prompt and generation tokens/sec plus peak memory, and saves the last result per model locally so the picker shows it. It never downloads anything and never changes the model file; models on remote storage are refused. The Control Center listens on 127.0.0.1 only, and its API refuses browser requests that are not same-origin (foreign `Origin` or `Sec-Fetch-Site`) with 403. The Debian edition's Tk Control Center shows the same labels in its **Models** tab (also `victor-ctl model fit`), at the saved context length. It warns when you select a model that won't fit, and asks before loading it. It has no per-model benchmark in the picker; **Run benchmark** under diagnostics benchmarks the selected model.
Import a model with `victor-model-import FILE.gguf` (or `--to-storage` for a chosen models drive). Downloading models is never automatic.

[Victorious Browser](https://github.com/Victorious93/victorious-browser) (Android) is the phone companion (Tools → VictorLinux PC): see the [companion API](docs/companion-api.md). It is an Android app, not a Linux desktop browser.

## Troubleshooting

| Symptom | Check |
|---|---|
| "No persistent storage found" | `victor-storage list`. A `VICTORDATA`/`TORIDATA` ext4 volume, or exactly one Linux volume that already has a `victorlinux/` folder, is found automatically. Otherwise `victor-storage state DRIVE`. |
| Banner: destination **missing** | The drive is unplugged or still enumerating: reconnect, then `victor-storage apply`. |
| Destination **ambiguous** / duplicate UUID | Two drives share an identity (cloned drive). Disconnect one or give it a new UUID. |
| Drive mounted **read-only** | NTFS hibernation/unclean flag or filesystem errors. Shut Windows down fully (disable Fast Startup) and check the disk there; VictorLinux does not force or repair it. |
| File refused on FAT32 | Files ≥ 4 GiB cannot exist on FAT32. Pick ext4/exFAT/NTFS or use split GGUF shards. |
| `make-usb.sh` says "4Kn" or "GPT is required" | See [docs/usb.md](docs/usb.md): 4Kn drives are data-only; MBR-only images over 2 TiB need `--allow-mbr-cap` or a rebuilt image. |
| Stick will not boot under Ventoy/UEFI | Use the default raw layout; Ventoy UEFI is unresolved. |

## Documentation

[User manual](docs/MANUAL.md) · [Boot checklist](docs/BOOT_CHECKLIST.md) · [Fleet acceptance checklist](docs/FLEET_ACCEPTANCE.md) · [Security audit](docs/SECURITY_AUDIT.md) ·
[Storage](docs/storage.md) · [Remote storage](docs/remote-storage.md) · [Boot media / USB](docs/usb.md) · [Phone boot drive](docs/PHONE_BOOT.md) · [Build](docs/build.md) · [Hardware & models](docs/hardware-and-models.md) · [AMD GPU](docs/amd-gpu.md) · [Remote access](docs/remote-access.md) ·
[Security](docs/security.md) · [Maintenance](docs/maintenance.md) · [Fleet integration](docs/fleet-integration.md) · [Companion API](docs/companion-api.md) · [Model Link](docs/model-link.md) · [Flash companion changes](docs/flash-companion-changes.md) ·
[Task adapters](docs/TASK_ADAPTERS.md) · [Phone mirroring](docs/phone-mirroring.md) · [Phone as keyboard](docs/phone-as-keyboard.md) · [Victorious Mesh](docs/victorious-mesh.md) · [Debian edition](debian-edition/README.md) · [Raspberry Pi edition](docs/raspberry-pi.md)
[Fleet integration plan](docs/FLEET_INTEGRATION_PLAN.md) · [Clients](docs/clients.md) · [Security backend (SET/Metasploit)](docs/security-backend.md) · [Setup Buddy](docs/SETUP_BUDDY.md) · [Agent rules](AGENTS.md)

## Night School demo

Night School adds an optional 30-step synthetic CPU demo for one approved paired phone. Set `training_demo_device` in the coordinator's `config.json` to the enrolled device ID, leave `training_receipt_path` unset and restart. Remove the setting and restart to disable. The demo fits a line to generated numbers. It never reads texts or changes a language model.

The approved phone can check progress, start one run or cancel by run ID. A retry with the same ID cannot restart it. Restarting the coordinator marks unfinished runs failed when the demo next loads. The local SQLite registry accepts up to 1,000 runs.

## Status and testing

* **No VictorLinux release is published.** For build artifacts and QEMU reports, see the [Arch ISO workflow](https://github.com/Victorious93/VictorLinux/actions/workflows/build-iso.yml) and [Debian ISO workflow](https://github.com/Victorious93/VictorLinux/actions/workflows/debian-iso.yml). Check the source commit on the run before using a result. See the [boot checklist](docs/BOOT_CHECKLIST.md) for the physical PC test.
* **Tested for this storage change** (see the [dated report](docs/2026-11-15-storage-testing.md)): partition planner unit tests; real `make-usb.sh` runs on loop devices including a sparse 3 TiB GPT validated by `sgdisk`;
  QEMU UEFI + BIOS boots of a *generic GRUB test image* written by the same code; multi-drive storage behaviour on real ext4 block devices (simultaneous use, reconnect in a different order, removal,
  duplicates, read-only, full); the Storage tab in Chromium.
* **Not tested:** physical drives, firmware, Secure Boot, exFAT/NTFS/FAT32/Btrfs/XFS mounts, GPU inference, phone-hosted boot, the Debian edition's storage, and Victorious Flash (not part of this README change).

```sh
python3 -m pytest -q tests debian-edition/tests/test_logic.py debian-edition/tests/test_layout.py
# Root + loop devices + sgdisk add the real-device tests; QEMU/OVMF/grub-mkrescue add the boot tests. Otherwise those tests skip.
# Needs Playwright and Chromium:
node tests/browser_ui.js
```

### Offline agent gateway test suite

`fleet/agent_eval/` runs deterministic, offline security and evaluation scenarios against the real proposal-only [agent gateway](fleet/docs/AGENT_GATEWAY.md) and a throw-away coordinator on `127.0.0.1`. It checks that unknown and coordinator operations, extra approval fields, path traversal in plan ids, public or DNS coordinator URLs, wrong certificate pins and revoked clients are refused, that one client cannot read another client's plan, and that prompt-injection text in a proposal is stored only as a proposal that still needs owner approval.

```sh
python3 fleet/agent_eval/harness.py --release-check          # exit 0 only if every required scenario passes
python3 fleet/agent_eval/harness.py --trace /tmp/vl-trace.jsonl   # optional local JSONL trace, content redacted by default
python3 -m unittest discover -s fleet/tests -p 'test_agent_gateway_eval.py' -v

# Optional scoring with agent-learning-kit (pinned, installed from PyPI, not vendored):
python3 -m venv .venv-eval && .venv-eval/bin/pip install -r fleet/agent_eval/requirements-eval.txt
.venv-eval/bin/python fleet/agent_eval/harness.py --kit
```

Tracing is off unless `--trace PATH` is given. It only appends to that local file (no exporter, no network), and records scenario, step, outcome and pass/fail with the step inputs redacted unless `--trace-content` is also passed. Before importing agent-learning-kit, the suite sets `AGENT_LEARNING_TELEMETRY=off` and `AGENT_LEARNING_SYNC=local`, turns off `FI_AUTO_INSTRUMENT`, and removes Future AGI / agent-learning API keys from its environment. The default run does not import the kit.

## Commands after the rename

| Previous | Now | | Previous | Now |
|---|---|---|---|---|
| `tori-open` | `victor-open` | | `tori-bench` | `victor-bench` |
| `tori-control-center` | `victor-control-center` | | `tori-capcheck` | `victor-capcheck` |
| `tori-diag` | `victor-diag` | | `tori-tls-cert` | `victor-tls-cert` |
| `tori-model-import` | `victor-model-import` | | | |

Implementation directory `/usr/local/lib/victorlinux`; account `victor`; cache `$XDG_CACHE_HOME/victorlinux`. Developer overrides: `VICTOR_DATA`, `VICTOR_RUN_DIR`, `VICTOR_LLAMA_ROOT`, `VICTOR_CC_PORT`, `VICTOR_PRIV`, `VICTOR_VOL_BASE`.
Public gateway routes are `/victor/health` and `/victor/capabilities`; the `/tori/` routes remain compatibility aliases. Existing data (`TORIDATA`, `tori/`) is reused without relabelling or moving it.
Some build metadata still names the former repository URL; this repository is [Victorious93/VictorLinux](https://github.com/Victorious93/VictorLinux).

## Victorious fleet

VictorLinux is part of the [Victorious Framework](https://victorious-framework.pages.dev), a family of Android and PC tools by Victorious. **It works standalone; fleet integrations are optional.** Related: [droidcommand-AI](https://github.com/Victorious93/droidcommand-AI), [victorious-flash](https://github.com/Victorious93/victorious-flash), [VictorSuite](https://github.com/Victorious93/VictorSuite), [Victorious-Keyboard](https://github.com/Victorious93/Victorious-Keyboard). The roster is in [victorious-fleet](https://github.com/Victorious93/victorious-fleet) and live status is in [fleet-manifest](https://github.com/Victorious93/fleet-manifest).

## Contributing

Issues and pull requests are welcome. Please describe what you changed and why, and keep documentation accurate to the code — do not invent features, builds, or test results.

## License

MIT. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Those files are unchanged by this README polish.

## Credits

This repository is a Victorious Framework fork of [sasha0552/ToriLinux](https://github.com/sasha0552/ToriLinux).
Original ToriLinux © [sasha0552](https://github.com/sasha0552), MIT. VictorLinux modifications © **Victorious / Victorious Framework**, same license unless a file states otherwise.
Upstream trademarks and product names remain their owners'.

Runtime and build components keep their own licenses: [llama.cpp](https://github.com/ggml-org/llama.cpp), [Arch Linux](https://archlinux.org/), [Debian](https://www.debian.org/),
[Ventoy](https://github.com/ventoy/Ventoy) (GPLv3, used unmodified as a separate tool), [scrcpy](https://github.com/Genymobile/scrcpy) (Apache-2.0), and the optional ComfyUI, SD.Next, InvokeAI, SillyTavern, vLLM and nvidia-pstated packs.

## Security checks

`.github/workflows/security-scan.yml` scans for committed secrets (gitleaks, full git history) and known-vulnerable dependencies (osv-scanner, plus direct Gradle dependencies) on every pull request, on pushes to `main` and weekly. It is report-only: findings show as warnings and in the run summary, with secret values redacted, and never block a merge.

[Planned VictorKVM and Phone Rack controls](docs/raspberry-pi.md#victorkvm-and-phone-rack) extend the optional Pi hub plan.
