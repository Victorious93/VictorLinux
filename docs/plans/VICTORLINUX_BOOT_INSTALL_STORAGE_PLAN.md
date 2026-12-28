# Plan: phone boot drive, USB writer, install-to-disk, phone boost, and remote storage

**Status: plan only.** Nothing in this document is implemented. No installer, gadget, USB-writer, disk or flashing code is added by this change. The owner approved this plan on Dec 27, 2026 (see Decisions below). Implementation still follows the hard safeguard in that section.

Labels: **[Certain]** = read in the current code or documents named here. **[Likely]** = follows from that evidence but has not been tried on hardware. **[Guessing]** = plausible, not confirmed.

## Decisions (Dec 27, 2026)

The owner approved this plan and decided:

1. **Install-to-disk:** Debian installer preview first, Arch later.
2. **v1 installer target:** only erases a spare or throwaway disk. Dual boot with Ubuntu comes later.
3. **First phone-boot test phone:** OnePlus Nord 5G.
4. **USB writer:** allow external drives not reported as USB, behind an extra explicit confirmation.
5. **Remote storage:** includes cloud providers alongside NAS/self-hosted, for user-chosen file storage only. Opt-in, credentials in a local owner-only file, never logged, no telemetry, never used for AI inference or model fallback. Remotes may hold model files only if the owner puts them there; inference stays local or on the mesh.
6. **First phone boost:** compute offload through Model Link over Victorious Mesh, one model first.
7. **Encrypted root:** LUKS2 encrypted root is offered from the first installer version.

**Hard safeguard:** all testing happens in QEMU or on loop devices. No writes, installs or flashes to real hardware until the owner picks a specific PC and spare disk and approves that install.

## Baseline reviewed

Reviewed on `origin/main` at `9a8eb9c` (2026-12-27). [Certain]

| Area | What exists today | Source |
|---|---|---|
| Editions | Arch at the repo root (Openbox + local web Control Center), Debian in `debian-edition/` (Xfce + Tk Control Center), Raspberry Pi in `pi-edition/`. All are live images. | `README.md` |
| Phone-hosted boot | The README says VictorLinux boots from USB or "from an ISO exposed by Victorious Flash on a supported rooted Android phone". The phone medium is **read-only**; persistence comes from a separate writable drive. Flash's no-root HTTP/EFI path is Ubuntu/casper only and is not supported for VictorLinux. Neither Flash path has been re-verified, and phone-hosted boot has never been recorded on real hardware. | `README.md`, `docs/BOOT_CHECKLIST.md` (Victorious Flash section), `docs/flash-companion-changes.md`, `docs/fleet-integration.md` |
| Victorious Flash Android (separate repo) | Already implements the rooted gadget: a capability probe (root, configfs `/config/usb_gadget`, legacy `/sys/class/android_usb`, `mass_storage` function, UDC), configfs and legacy expose scripts that set `lun.0` `removable=1`, `cdrom=0|1`, `ro=1`, back up and restore the original USB state, and refuse non-regular files and device paths. Its own README says real rooted devices and real PC boots are **not verified yet**. | `Victorious93/victorious-flash` `android/README.md`, `gadget/Probe.kt`, `gadget/GadgetScripts.kt` (commit `0474fbf`) |
| Boot media writer | `scripts/make-usb.sh` writes a hybrid ISO raw plus `VICTORDATA`. `write` needs the device path **and** `--confirm-serial`, re-reads the identity right before writing, and refuses the system disk, the workspace disk, the live boot medium, mounted devices and non-USB transports. The plan is validated before anything is erased. | `scripts/make-usb.sh`, `docs/usb.md` |
| Install inventory | `victor-install-check` is a read-only disk inventory. Every disk is reported `install_allowed: False`. It is not an installer. | `fleet/bin/victor-install-check`, `fleet/victorfleet/install_preflight.py`, `docs/pc-node.md` |
| Debian installer preview | Optional `debian-edition/build.sh --installer-preview` embeds Debian Installer (live mode, graphical and text). The preseed fixes the owner name `victor` and runs `victor-install-finalize`; disk, partitioning, encryption and password stay interactive. Installed-only data lives in `/var/lib/victorlinux/installed-data` (`victor-installed-storage`). `victor-installed-backup` does backup/verify/restore of settings. Documented as "disposable VM disks only". | `debian-edition/docs/INSTALL_PREVIEW.md`, `debian-edition/installer-preview/`, `debian-edition/build.sh` |
| Installer CI | Open PR #243 (`claude/auto-install-vm`) adds an unattended QEMU install test of the installer preview for BIOS and UEFI, and fixes the owner account it found broken. Not merged at review time. | PR #243 |
| Permanent-install roadmap | "Make Debian permanent installation the first supported installed-OS path." Gates: blank-disk install in QEMU for UEFI and BIOS, preservation of another OS, encryption, cancellation, wrong-disk refusal, reboot without USB. "Do not replace the owner's Ubuntu installation until release gates are satisfied." | `docs/VICTORLINUX_REMAINING_WORK.md`, `docs/pc-node.md` |
| ISO boot modes | Arch ISO: `bootmodes=("bios.syslinux" "uefi.systemd-boot")`. Debian ISO: `--binary-images iso-hybrid --bootloaders "grub-efi,syslinux"`. Both are hybrid ISOs. Secure Boot is not supported. | `profiledef.sh.jinja2`, `debian-edition/build.sh`, `docs/BOOT_CHECKLIST.md`, `docs/security.md` |
| USB writer | Arch: `scripts/make-usb.sh` has `list`, `plan`, `write`, `verify` and `update`. Default `raw` layout writes the hybrid ISO plus `VICTORDATA`; optional `ventoy` layout. `write` refuses non-USB transports (internal disk?) unless in loop-device test mode, and refuses the system, workspace and live-boot disks and mounted devices. `update` rewrites only the OS image area and keeps `VICTORDATA` in place. Debian: `debian-edition/scripts/provision-usb.py` uses Ventoy, confirms with `ERASE <model>:<serial>:<bytes>`, and has `--allow-non-usb` as an explicit override. | `scripts/make-usb.sh`, `docs/usb.md`, `debian-edition/scripts/provision-usb.py`, `debian-edition/docs/USB.md` |
| Persistence | Only application data on `VICTORDATA` (or a chosen ext4/btrfs/xfs drive) persists. There is no live-boot overlay persistence, and Ventoy's persistence plugin is not used. Opt-in LUKS2 `VICTORDATA` exists. | `debian-edition/docs/PERSISTENCE.md`, `docs/usb.md`, `docs/encrypted-victordata.md` |
| Network / remote storage | No rclone, SSHFS, SMB/CIFS, WebDAV or S3 support was found. `nfs-utils` is in the Arch package list, but no VictorLinux feature mounts network shares. The offline proof counts non-loopback destinations. "No telemetry, no auto-update, no cloud fallback." | `packages.x86_64.jinja2`, `docs/offline-proof.md`, `docs/security.md`, `README.md` |
| Phone features | Model Link (paired phones use the PC's models), Victorious Mesh (standard tailscale to your own Headscale, off by default), phone mirroring (scrcpy/adb), phone as keyboard/mouse (USB HID needs root on the phone; Bluetooth and Wi-Fi off by default), phone microphone (`victor-mic`), Continuity grants (default-deny, scoped by peer, direction, capability, expiry), Fleet coordinator and Linux worker, RustDeskV, Wi-Fi hotspot (isolated, no internet sharing). | `docs/model-link.md`, `docs/victorious-mesh.md`, `docs/phone-mirroring.md`, `docs/phone-as-keyboard.md`, `docs/phone-microphone.md`, `fleet/victorfleet/continuity.py`, `fleet/docs/LINUX_WORKER.md`, `docs/rustdeskv.md`, `docs/wifi-hotspot.md` |

VictorModem and VictorCam are **not mentioned anywhere in this repository**. [Certain] Any tie-in depends on those apps' own repos and protocols, which were not reviewed for this plan.

---

## 1. Phone as a bootable drive for VictorLinux

### Approach

The rooted phone acts as a USB **device** and presents one VictorLinux ISO to the PC as a read-only USB disk (DriveDroid-style). The PC firmware boots it like a USB stick. VictorLinux itself runs on the PC and uses the PC's CPU/GPU. [Certain] that this is the design already described in `docs/fleet-integration.md`.

**This mostly exists already in Victorious Flash.** [Certain] The recommendation is to **reuse Flash's gadget mode and not write a second gadget implementation in VictorLinux.** VictorLinux's part is:

1. A short guide, `docs/PHONE_BOOT.md`, covering: copy the ISO and its SHA-256 to the phone, let Flash verify it, run Flash's capability check, expose as **disk** (not CD-ROM) first, pick the phone in the PC boot menu, keep the phone connected and awake until shutdown, then stop and restore USB.
2. A read-only `victor-boot-source` report on the PC side (optional, later): show whether the live medium is a USB stick, a phone gadget (USB vendor/product strings, removable flag) or internal, so the boot checklist can record which path was tested. It changes nothing.
3. A device matrix in the boot checklist results table, filled in only from real boots.

### Image format: hybrid ISO, disk mode vs CD-ROM mode

- Both VictorLinux ISOs are hybrid images with BIOS (syslinux) and UEFI boot. [Certain]
- **Disk mode** (`cdrom=0`, `ro=1`): the PC sees a USB hard disk with the hybrid partition table. This is the mode a raw-written stick uses, and the one `make-usb.sh` and the storage tests are built around. Recommended default. [Likely] to boot wherever the raw stick boots.
- **CD-ROM mode** (`cdrom=1`): the PC sees a USB optical drive and boots through El Torito. Useful only if a firmware refuses the disk presentation. Support depends on the phone kernel (see devices). [Likely]
- UEFI vs legacy BIOS: decided by the PC firmware and the ISO, not by the phone. Secure Boot stays off, as for the USB stick. [Certain] that Secure Boot is unsupported.
- Persistence: the phone LUN stays read-only on purpose. Settings and models go on a separate writable drive chosen with `victor-storage state DRIVE`. [Certain] from `docs/BOOT_CHECKLIST.md` and `docs/flash-companion-changes.md`.
- If the PC later installs VictorLinux to its internal disk (capability 2), the phone-hosted ISO can serve as the install medium. That is the only link between capabilities 1 and 2.

### What it needs

- Root on the phone (Magisk or equivalent). Android has no non-root API to act as a USB disk. [Certain] (Flash README)
- Kernel USB gadget support: either configfs (`CONFIG_USB_CONFIGFS` + `CONFIG_USB_CONFIGFS_MASS_STORAGE`, `/config/usb_gadget`) or legacy `android_usb` (`/sys/class/android_usb/android0`) with the `mass_storage` function, plus a UDC. [Certain] (Flash `Probe.kt`)
- A USB data cable. Enough free phone storage for the ISO.
- Nothing extra on the PC beyond firmware USB boot support.

### Device assessment

Kernel evidence comes from public kernel source **defconfigs**, not from the kernels actually installed on the phones. A defconfig shows what the vendor or ROM kernel source enables; a custom kernel or ROM can differ. The real answer for each phone is Flash's capability check run on that phone.

| Device | Evidence | Assessment |
|---|---|---|
| OnePlus 7T (HD1905), rooted, Kali NetHunter ROM | OnePlus OSS `android_kernel_oneplus_sm8150`, branches `oneplus/SM8150_R_10.0` and `oneplus/sm8150_s_12.1_op7pro`, `sm8150-perf_defconfig`: `CONFIG_USB_CONFIGFS=y`, `CONFIG_USB_CONFIGFS_MASS_STORAGE=y`, `CONFIG_USB_CONFIGFS_F_HID=y`. | Configfs backend. [Likely] disk mode works if the NetHunter kernel keeps these options. CD-ROM mode [Likely] available on configfs (the `lun.0/cdrom` attribute is standard there). Best first candidate. [Guessing] until probed. |
| OnePlus Nord 5G, rooted | OnePlus OSS `android_kernel_oneplus_sm7250`, branches `oneplus/SM7250_R_11.0` and `oneplus/sm7250_s_12.1_oneplus_nord`, `lito-perf_defconfig`: `CONFIG_USB_CONFIGFS=y`, `CONFIG_USB_CONFIGFS_MASS_STORAGE=y`, `CONFIG_USB_CONFIGFS_F_HID=y`. | Configfs backend. [Likely] disk mode works. Whether the installed kernel matches the OSS config is [Guessing]. |
| Nexus 6 (x2), crDroid + Magisk | LineageOS `android_kernel_moto_shamu`, `lineage-18.1`: kernel 3.10, `CONFIG_USB_G_ANDROID=y` (legacy `android_usb`), `f_mass_storage` built into `android.c`, with a `cdrom` attribute on the mass_storage function and a `luns` attribute accepting `rom`. | Legacy backend, which Flash already supports. [Likely] disk mode works. CD-ROM mode [Likely] possible through `cdrom` or `luns=rom`, but Flash's legacy CD-ROM path looks for `f_mass_storage/lun/cdrom`; whether that exact path exists on shamu is [Guessing]. crDroid's kernel may differ from LineageOS. USB 2.0, so boot is slower. [Guessing] |
| Nexus 6P, crDroid + Magisk | LineageOS `android_kernel_huawei_angler`, `lineage-17.1`: kernel 3.10, `CONFIG_USB_G_ANDROID=y`, `f_mass_storage` in `android.c`, `luns` attribute accepting `rom`; no `cdrom` attribute listed on the function. | Legacy backend. [Likely] disk mode works. CD-ROM mode would need `luns=rom`, which Flash does not write today. [Guessing] Whether crDroid matches. USB-C but USB 2.0 speeds. |

Common risks on all phones: the vendor USB HAL can reset the gadget configuration behind the app [Likely] (Flash README lists this as unverified); battery savers can suspend the phone; MTP/ADB/tethering stop while an image is exposed [Certain] (Flash README); gadget and OTG host mode cannot share one port [Certain] (`docs/BOOT_CHECKLIST.md`).

### Risky steps and safeguards

Nothing here writes to the PC's disks. The risks are on the phone's USB state and on a bad image.

- Expose only a verified image: Flash checks the SHA-256 before exposing. [Certain] that Flash verifies images.
- Read-only LUN (`ro=1`), so the PC cannot modify the ISO on the phone. [Certain] in Flash scripts.
- Back up and restore the original USB configuration; offer "Restore USB" after a crash; a phone reboot resets USB. [Certain] in Flash.
- Keep the phone awake and powered during boot and the session.
- Do not expose internal phone partitions, only image files in the app's folder. [Certain] Flash refuses `/dev`, `/proc`, `/sys`.

### Effort

**S** for VictorLinux: documentation, an optional read-only boot-source report, and checklist rows. The gadget itself is Flash's work. **M** if device testing finds a Flash gap (for example legacy CD-ROM selection on the Nexus kernels), because that fix belongs in the Flash repo.

### Open questions

- ~~Which phone should be the first test device?~~ **Answered:** OnePlus Nord 5G.
- Is a separate writable data drive available for persistence during phone-boot tests?

---

## 2. Install VictorLinux to the internal disk as the main OS

### Live/boot path vs install path

| | Live / boot path (today) | Install-to-disk path (planned) |
|---|---|---|
| Medium | USB stick or phone-hosted ISO | Started **from** a live medium, writes to an internal disk |
| Writes to internal disks | None. Storage uses existing drives in place. | Yes, destructive to the chosen target |
| Entry point | Boot menu → live session | A separate, clearly named "Install VictorLinux to disk" entry or command, never started automatically |
| Result | Portable session; state on `VICTORDATA` or a chosen drive | VictorLinux boots from the internal disk without the medium |

The live path stays unchanged and stays the default. [Certain] that the Debian preview already keeps live boot available.

### Recommendation

**Make the existing Debian installer preview the first supported install-to-disk path.** [Certain] that `docs/VICTORLINUX_REMAINING_WORK.md` already names Debian as the first installed-OS path, and the preview, its finalize step, installed storage mapping, backup tool and QEMU harness already exist.

- Finish the preview's acceptance gates in `debian-edition/docs/INSTALL_PREVIEW.md`, starting with PR #243's unattended BIOS/UEFI install test once it is green and merged.
- Add the missing safeguards below around Debian Installer (pre-install disk check, confirmation, dual-boot detection) rather than replacing it.
- Calamares: a graphical alternative, but a new installer stack to package, theme and audit. Not recommended first.
- Arch edition: no installer exists. [Certain] (no installer files at the root). Later, add a small `victor-install` CLI that copies the live squashfs to the target and installs a bootloader, reusing the Debian safeguards. `archinstall` needs network package downloads, which conflicts with the offline, no-automatic-download rule for an installed system built from the ISO. [Likely]

### Partitioning and bootloader (proposed defaults)

- GPT on UEFI. On legacy BIOS, GPT with a BIOS boot partition, or MBR if the firmware needs it.
- UEFI: EFI System Partition (FAT32, about 512 MiB) + root.
- Optional separate `/home`.
- Optional LUKS2 encrypted root (argon2id, same family as the opt-in LUKS2 `VICTORDATA`). Passphrase typed at the prompt, never on a command line or in logs.
- Data: the installed system keeps its own private data directory (`victor-installed-storage`). An existing `VICTORDATA` drive can be **reused in place** as a chosen storage drive, never formatted by the installer, and never auto-selected. [Certain] that `victor-install-finalize` says "never reuse attached USB data" automatically.
- Bootloader: GRUB for both UEFI and BIOS, because it handles dual-boot detection. systemd-boot is UEFI-only and weaker for dual boot. Debian Installer already installs GRUB. [Certain] for UEFI/BIOS bootloader choice being d-i's job.
- Secure Boot: not supported today. [Certain] The installed system would also need Secure Boot off at first. Signed shim support is later work.
- Dual boot: detect other operating systems read-only (`os-prober` or partition inspection) and show them in the plan. "Alongside" must shrink or reuse free space only after an explicit choice, and must warn that shrinking can lose data. Windows Fast Startup/hibernation and BitLocker disks are shown as warnings.

### Destructive steps

1. Creating or changing the partition table on the target disk.
2. Formatting the ESP, root, and optional home/swap.
3. Optional LUKS formatting.
4. Installing GRUB to the ESP or disk.
5. Shrinking an existing partition for "alongside".

### Safeguards (all required before any write)

- **Dry-run plan preview first**: target disk (model, serial, size, transport), current partitions and detected operating systems, the exact new layout, and what will be erased. Nothing is written at this stage.
- **No default target.** The user must pick the disk.
- **Refuse** the disk the live session booted from, the phone gadget or USB source medium, mounted disks, read-only disks, and disks backing the running system. Reuse the refusal logic in `make-usb.sh` and `victor-install-check`.
- **Typed confirmation with the disk serial**, like `make-usb.sh write --confirm-serial`. For a full wipe, a second phrase such as `ERASE <serial>`. Re-read the disk identity right before writing and abort if it changed.
- **Explicit choice between "erase whole disk" and "install alongside"**, with no default.
- **Backup warning** before the confirmation, pointing to `victor-installed-backup` for an existing VictorLinux install and to the owner's own backup for other systems.
- **Encryption confirmation** naming the target, like `ENCRYPT /dev/sdX`.
- **Log** the plan and result without secrets.
- **Testing only on QEMU with disposable disks** (loop/qcow2), BIOS and UEFI, including cancellation, wrong-disk refusal, alongside with a second fake OS disk, and encrypted root. Never test erase on a real primary system. Physical installs only on a spare disk after the VM gates pass and the owner approves.

### Effort

**L.** The Debian preview exists, but the safety wrapper, dual-boot and alongside handling, encryption, VM acceptance and physical acceptance are all still open. The Arch installer is additional **L** work later.

### Open questions

- ~~Debian first, Arch later?~~ **Answered:** Debian installer preview first, Arch later.
- ~~Should encrypted root be offered in the first version or after the plain install passes?~~ **Answered:** LUKS2 encrypted root is offered from the first installer version.
- ~~Is dual boot with the existing Ubuntu needed, or is "erase a spare disk" enough at first?~~ **Answered:** v1 only erases a spare or throwaway disk; dual boot with Ubuntu comes later.
- Which PC and which spare disk can be used for the first physical install? **Still open.** Until the owner picks both and approves that install, testing stays in QEMU and on loop devices.

---

## 3. Phone as a boost when VictorLinux is the main OS

### Approach

When a paired phone is plugged in over USB, or reachable over Victorious Mesh, the installed VictorLinux offers optional "phone boost" actions. Each action reuses an existing feature. Nothing turns on by itself: plugging in only **shows** what is available.

Proposed: a **Phone Boost** panel in the Control Center (Arch web and Debian Tk), plus a CLI, listing paired phones and the capabilities each one offers, each with its own on/off switch.

| Boost | Reuse | Transport | Notes |
|---|---|---|---|
| Compute offload (phone helps the PC) | Fleet coordinator + worker protocol; Model Link is the reverse direction (phone uses PC models) | Mesh, or USB with `adb reverse` tunnel | The phone runs a small model or jobs as a fleet worker. Useful for small models or parallel jobs; a phone is usually slower than the PC GPU. [Guessing] on real benefit until measured. Needs a phone-side worker that speaks the fleet protocol. |
| Cellular data path | USB tethering (RNDIS/NCM) or phone hotspot; VictorModem if it offers a data path | USB or Wi-Fi | Opt-in network choice. VictorLinux never routes through the phone unless the owner turns it on. Metered-data warning. |
| Camera as webcam | Phone mirroring (scrcpy camera support) or VictorCam | USB (adb) | Needs a virtual camera device on the PC (for example `v4l2loopback`), which is not in the Arch package list today (see note below). |
| Microphone | `victor-mic` phone microphone | LAN/Mesh, pinned TLS | Already implemented; not physically verified. [Certain] |
| Keyboard, mouse, remote control | Phone as keyboard (USB HID, Bluetooth, Wi-Fi), phone mirroring | USB/Bluetooth/Wi-Fi | Already implemented; USB HID needs root on the phone. [Certain] |
| Second screen | Phone mirroring shows the phone on the PC; showing the PC on the phone would be new or use RustDeskV client on the phone | USB/Mesh | Second-screen direction (PC → phone display) is [Guessing] until the phone apps are checked. |
| Sensors, notifications, clipboard, files | Continuity grants | Mesh | Continuity is default-deny and scoped; phone-side enforcement and Mesh transport are separate work. [Certain] |

Note: `v4l2loopback` does not appear in `packages.x86_64.jinja2` or the Debian package lists. [Certain]

### USB plug-in detection

- A udev rule can notice an Android device and notify the desktop. It must only show a prompt, never start adb, tethering or capture.
- USB mode conflict: a phone in mass-storage/gadget boot mode, MTP, tethering, or HID mode uses different USB functions. The panel should show the current mode and what switching would stop.

### Safeguards

- Off by default; every boost is opt-in per phone.
- Pairing-based: existing Pair phone / fleet pairing, pinned TLS or Mesh. No cloud, no relay, no telemetry.
- Continuity-style grants for data access; revoke removes grants.
- Admin Control Center stays on `127.0.0.1`.
- No automatic downloads of phone apps or models.
- Unplugging or revoking stops the boost cleanly.

### Effort

**M** for the panel that gathers existing features (mic, keyboard, mirroring, Mesh status). **L** for compute offload from the phone and webcam, because they need phone-side support and new PC pieces.

### Open questions

- ~~Which boost matters most first?~~ **Answered:** compute offload through Model Link over Victorious Mesh, one model first.
- Should the phone ever send its cellular data to the PC by default when plugged in? (Recommend no.)
- Do VictorModem and VictorCam have documented protocols to reuse?

---

## 4. Write VictorLinux to any USB flash drive or external media

This generalizes item 1: the phone is one way to present the same hybrid ISO; a USB stick, USB SSD/HDD or SD card (through a USB reader) is another. The goal is one safe writer for bootable live media with optional persistence, on any removable or external drive the owner picks.

### Options compared

| Option | How it works | Pros | Cons | Verdict |
|---|---|---|---|---|
| Raw hybrid ISO (`dd`-style) | Write the ISO bytes to the start of the drive; the hybrid partition table makes it bootable in BIOS and UEFI. | Same layout the storage tests and QEMU boots used; simple; read-only OS area. | One OS per drive; the whole drive is rewritten unless the writer preserves later partitions. | Base layout. [Certain] it is the default in `make-usb.sh`. |
| Ventoy-style multi-ISO | Install Ventoy once; copy ISO files onto an exFAT partition; Ventoy's menu boots them. | Several ISOs on one drive; updates are file copies. | Ventoy UEFI did **not** boot this Arch ISO in the emulator; Ventoy is GPLv3 (used unmodified as a separate tool); extra boot layer. | Keep as an option, not the default. [Certain] from `scripts/make-usb.sh` comments and `README.md`. |
| Existing `make-usb.sh` planner | Computes the layout from measured size and sector sizes, validates before erasing, adds `VICTORDATA`, supports GPT beyond 2 TiB, `update` keeps data. | Already built and loop-tested, with serial confirmation and refusals. | Refuses non-USB transports, so some external drives (for example Thunderbolt/NVMe enclosures that report `nvme` or `sata`) would be refused. [Likely] | **Reuse it.** [Certain] it exists and is tested on loop devices. |
| Debian `provision-usb.py` | Ventoy + `VICTORDATA` for the Debian edition. | Existing Debian workflow. | Ventoy-based; not re-tested for multi-TB. | Keep for Debian; align its checks with the Arch writer over time. [Certain] |

### Approach

1. Keep `make-usb.sh` as the engine. Do not add a second writer.
2. Add a clear "external media" path: allow USB sticks, USB SSDs/HDDs and SD readers, and let the owner explicitly include an external drive whose transport is not reported as `usb`, with an extra warning and the same serial confirmation. Internal disks stay refused.
3. Offer a guided front end (CLI first, later a Control Center Storage tab action) that always runs `plan` and shows the preview before `write`.
4. Persistence: keep the current model, `VICTORDATA` or a chosen drive for settings, chats and models. Do not add live overlay persistence unless the owner asks; it changes how the OS itself is stored and is not used today. [Certain] overlay persistence is not used.
5. Phone-hosted boot (item 1) stays read-only and uses a separate writable drive for persistence.

### What it needs

- Root on the machine doing the write; `parted`/`sgdisk`, `e2fsprogs`, `dosfstools`, `cryptsetup` for optional LUKS2. [Certain] these are in the Arch package list or already used by `make-usb.sh`.
- Ventoy only for the optional Ventoy layout (pinned and checksum-verified).

### Destructive steps and safeguards

Writing boot media **erases the whole target drive**.

- Dry-run preview: `plan` prints the target identity, layout, data size and minimum before anything is written. [Certain] today.
- Refuse internal disks, the disk the running system booted from, the workspace disk, the live medium, and mounted devices. [Certain] today for `make-usb.sh`.
- Never pick a target by size. No default target.
- Typed confirmation with the serial (`--confirm-serial`), and re-read the identity right before writing. [Certain] today.
- Separate confirmation for LUKS2 (`ENCRYPT /dev/sdX`). [Certain] today.
- Read-back verification of the written ISO. [Certain] `verify` exists.
- Backup warning: everything on the target is lost.
- Testing only on loop devices and in QEMU (UEFI and BIOS), as the existing storage tests do. Physical sticks only with the owner's approval.

### Effort

**S–M.** Most of the writer exists. The work is the external-media allowance, a guided preview, and aligning Debian checks. Real-stick and firmware testing is still open.

### Open questions

- ~~Should external drives that do not report `usb` transport be allowed with an extra confirmation?~~ **Answered:** yes, behind an extra explicit confirmation.
- Is multi-ISO Ventoy needed, given its UEFI problem with the Arch ISO?

---

## 5. Optional remote or network storage when installed

### Approach

When VictorLinux is installed (especially as the main OS), let the owner attach network storage as extra **destinations** in the existing multi-drive storage model and Storage tab: a NAS share, a drive on another PC, or a cloud storage account the owner chooses.

| Protocol | Tool | Fits |
|---|---|---|
| SMB/CIFS | kernel `cifs` mount | Windows shares and most NAS boxes |
| NFS | `nfs-utils` (already in the Arch list) | Linux NAS / servers |
| SSHFS (SFTP) | `sshfs` over SSH | Another Linux machine, key-based |
| WebDAV | `davfs2` or rclone | Nextcloud-style servers the owner runs |
| S3-compatible | rclone | Object storage the owner chooses |
| Many clouds | rclone | Only accounts the owner configures |

None of rclone, sshfs, cifs-utils, smbclient or davfs2 is in the package lists today. [Certain] Adding them is a packaging choice; they must not pull anything at runtime.

### Rules

- **Strictly opt-in.** Nothing is mounted or contacted until the owner adds a remote. No discovery scans.
- **Not a dependency.** Local AI, boot and local storage work with no remote configured or reachable. A missing remote shows as "unavailable", never blocks boot.
- **No automatic downloads.** VictorLinux never syncs or downloads from a remote by itself; copies happen only when the owner starts them.
- **No cloud fallback.** Remotes are user-chosen file storage only. They are never used to run inference, fetch models automatically, or replace the local model. Model files on a remote may be read in place only if the owner selects that remote as a model library, and inference still runs on the PC. [Likely] this keeps the existing rule intact.
- **Credentials** (passwords, keys, tokens, rclone config) live in a local store on the state drive with mode 0600, or are entered at mount time. They are never logged, never shown in diagnostics, and never put on a command line. Prefer SSH keys over passwords.
- **No telemetry.** Remote traffic will appear in the offline proof's destination counts, which is expected and should be labelled as owner-configured.
- Tie into `victor-storage`: a remote appears as a volume with a "network" type, can be chosen as a destination for models, documents, downloads, outputs or backups, and is not allowed for application state at first (network filesystems may not give reliable locking or permissions). [Likely]
- Encrypted backups (`docs/storage-health-backups.md`) can target a remote backup folder, still encrypted locally before upload.

### Safeguards

- Show the remote address and share before connecting; confirm before saving credentials.
- Mount read-only by default for model libraries; writable only when chosen.
- Unmount cleanly; handle disconnects without hanging the desktop.
- Removing a remote deletes its saved credentials.
- Test with local fake servers (for example a local Samba/NFS/SFTP container or loopback server), never a real account in CI.

### Effort

**M** for SMB/NFS/SSHFS destinations in the Arch Storage tab. **L** if rclone cloud backends, the Debian edition, and offline caching are included.

### Open questions

- Which protocols first? (Recommend SMB and NFS for a home NAS, then SSHFS.)
- ~~Should cloud providers be included at all, or only self-hosted/NAS remotes?~~ **Answered:** cloud providers are included alongside NAS/self-hosted, for user-chosen file storage only.
- ~~May a remote hold model files, or only documents and backups?~~ **Answered:** a remote may hold model files only if the owner puts them there; inference stays local or on the mesh, never a fallback.

---

## Suggested order

1. Phone boot drive: docs + device probe results from Flash's capability check; real boot tests per phone.
2. USB writer: extend `make-usb.sh` for external media with the same safeguards.
3. Install-to-disk: finish the Debian installer preview gates in QEMU, then add the safety wrapper.
4. Phone boost: panel over existing features, then compute offload and webcam.
5. Remote storage: opt-in SMB/NFS/SSHFS destinations, after the installed-OS path is stable.

## Not verified

No phone-hosted boot, no write to a physical USB drive, no installation to a real disk, no phone boost, and no remote storage mount has been run on real hardware for this plan. [Certain]
