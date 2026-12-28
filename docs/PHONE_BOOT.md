# Boot a PC from a phone (Victorious Flash), starting with the OnePlus Nord 5G

A rooted Android phone can act as a read-only USB disk that holds one VictorLinux ISO, so a PC can boot VictorLinux with no USB stick
(DriveDroid-style). The phone side is done by **[Victorious Flash](https://github.com/Victorious93/victorious-flash) for Android**, a separate
repository. VictorLinux does not contain USB gadget code and does not add any. This page is the VictorLinux side: which image to use, how to
prepare the phone with Flash, how to boot, where persistence comes from, and how to record the result.

The first phone chosen for a real test is the **OnePlus Nord 5G** (rooted). No phone-hosted boot has been recorded on real hardware yet. [Certain]

- **[Certain]**: written in code or a current document.
- **[Likely]**: follows from that, but not tried on real hardware.
- **[Guessing]**: plausible, not confirmed.

## What this is, and what it is not

| | Phone as boot drive (this page) | USB stick or external drive ([usb.md](usb.md)) | Install to the internal disk |
|---|---|---|---|
| Where the OS image lives | An ISO **file** on the phone, exposed read-only | Written raw to the drive by `scripts/make-usb.sh` (erases the drive) | Copied to the PC's disk by an installer |
| Writes to the PC's disks | None | None (only the chosen stick) | Yes, destructive |
| Persistence | A **separate** writable drive chosen with `victor-storage state DRIVE` | `VICTORDATA` on the same stick, or a chosen drive | The installed system |

The phone medium is read-only on purpose, so settings, chats and models are not saved on the phone. [Certain] ([BOOT_CHECKLIST.md](BOOT_CHECKLIST.md))

## Disk mode or CD-ROM mode

Both VictorLinux ISOs are hybrid images that boot in BIOS and UEFI mode. [Certain]

- **Disk mode** (Flash: disk, `cdrom=0`, read-only): the PC sees a USB hard disk with the hybrid partition table, the same presentation as a
  raw-written stick. **Use this first.** [Likely] to boot wherever the raw stick boots.
- **CD-ROM mode** (Flash: CD-ROM, `cdrom=1`): the PC sees a USB optical drive and boots through El Torito. Try it only if the PC firmware does not
  list or start the disk presentation. [Likely]
- UEFI or legacy BIOS is decided by the PC firmware and the ISO, not by the phone. Secure Boot is not supported; turn it off. [Certain]

## What you need

- A **rooted** phone (Magisk or equivalent). Android has no non-root way to act as a USB disk. [Certain] (Flash Android README)
- Kernel USB gadget support on the phone: configfs (`/config/usb_gadget` with mass storage) or legacy `android_usb`, plus a UDC. Flash's
  capability check gives the real answer for the phone in your hand. [Certain] (Flash Android README)
- The Victorious Flash Android app. There is no signed release; it comes as a debug APK from Flash's **Android** CI workflow. [Certain] (Flash README)
- The VictorLinux ISO and its `.sha256` file, copied to the phone. Free phone storage at least the size of the ISO.
- A USB **data** cable between the phone and the PC.
- Optional, for persistence: a separate writable drive (ext4/btrfs/xfs) that you select after boot with `victor-storage state DRIVE`.
- Nothing extra on the PC beyond firmware support for booting from USB.

Flash's no-root HTTP/EFI path is for Ubuntu/casper only and is **not supported** for VictorLinux. [Certain]

## Phones

Kernel evidence comes from public kernel source defconfigs, not from the kernels installed on the phones. A custom kernel or ROM can differ.
Run Flash's capability check on the phone to find out. [Certain] that this is the limit of the evidence.

| Phone | Evidence | Assessment |
|---|---|---|
| **OnePlus Nord 5G, rooted (first test phone)** | OnePlus OSS `android_kernel_oneplus_sm7250`, `lito-perf_defconfig`: `CONFIG_USB_CONFIGFS=y`, `CONFIG_USB_CONFIGFS_MASS_STORAGE=y` | Configfs backend. Disk mode [Likely] works. Whether the installed kernel matches the OSS config is [Guessing]. |
| OnePlus 7T (HD1905), rooted, Kali NetHunter ROM | OnePlus OSS `android_kernel_oneplus_sm8150`, `sm8150-perf_defconfig`: configfs and configfs mass storage enabled | Configfs backend. Disk mode [Likely] works if the NetHunter kernel keeps these options. [Guessing] until probed. |
| Nexus 6 (x2), crDroid + Magisk | LineageOS `android_kernel_moto_shamu`: legacy `android_usb` with mass storage | Legacy backend, which Flash supports. Disk mode [Likely] works. USB 2.0, so slower. [Guessing] |
| Nexus 6P, crDroid + Magisk | LineageOS `android_kernel_huawei_angler`: legacy `android_usb` with mass storage | Legacy backend. Disk mode [Likely] works. CD-ROM mode may not be selectable by Flash on this kernel. [Guessing] |

## Steps (OnePlus Nord 5G)

1. **Check the ISO on the PC.** Keep the `.sha256` next to it and run `sha256sum -c EXACT.iso.sha256`.
2. **Copy the ISO and its `.sha256` to the phone** (for example to Download). Copying files to the phone does not change the PC's disks.
3. **Install Victorious Flash for Android** and grant it root when it asks.
4. **Run Flash's capability check.** Continue only if it reports that the phone can act as a USB disk. If it says the kernel has no mass storage
   function, stop and record that in the checklist. Do not try to change the phone's kernel or bootloader for this.
5. **Pick the ISO in Flash** with the file picker and give it the expected SHA-256 from the `.sha256` file. Flash copies the image into its own
   folder and hashes it. **Expose stays blocked unless the hashes match.** [Certain] (Flash Android README)
6. **Choose disk mode** (not CD-ROM) and read Flash's warning: USB file transfer, ADB and tethering stop while the image is exposed. Confirm.
7. **Connect the phone to the PC** with the data cable, then expose the image. Keep the phone awake, and preferably charging from another source
   if you have one; do not let a battery saver suspend it.
8. **Boot the PC and open its firmware boot menu** (often Esc, F10 or F12; vendor-specific, [Guessing] for any given machine). Pick the phone's
   USB entry, UEFI first, then legacy if UEFI does not start. Do not pick the internal disk.
9. **Use VictorLinux.** If you want settings to persist, attach the separate writable drive and select it with `victor-storage state DRIVE`.
10. **Record what you booted from** (read-only, changes nothing):
    ```sh
    victor-boot-source          # or: victor-boot-source --json
    ```
    A phone exposing an image and a USB stick both look like USB disks. The report says "phone" only as a hint based on the USB maker/product
    strings (for example the Linux kernel's default "Linux File-Stor Gadget"). Write down the strings it shows.
11. **Shut the PC down before unplugging the phone.** The live system reads the OS from the phone while it runs.
12. **Stop exposing in Flash** and let it restore the phone's original USB setup. If Flash reports a leftover backup after a crash, use its
    **Restore USB** action. Rebooting the phone also resets USB. [Certain] (Flash Android README)
13. If disk mode did not boot, repeat from step 6 with **CD-ROM mode** and record both results.

## Safety

- Nothing on this page writes to the PC's disks or to the phone's partitions. Flash exposes only regular image files in its own folder and refuses
  device paths. [Certain] (Flash Android README)
- The exposed image is read-only, so the PC cannot change the ISO on the phone. [Certain] (Flash Android README)
- Gadget mode (phone is the USB device) and OTG (phone is the USB host) cannot share one port. [Certain]
- Do not unlock, flash or change the phone's bootloader for this. Nothing here needs it.

## Not verified

No phone-hosted boot of VictorLinux, on the OnePlus Nord 5G or any other phone, has been run on real hardware. `victor-boot-source` has been run
only on this project's build machine, which is an installed system, not a live boot. [Certain]
