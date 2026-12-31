# RustDesk stick

A small USB stick that starts an Intel or AMD PC (64-bit) into its own Linux with [RustDesk](https://github.com/rustdesk/rustdesk)
already running, so you can reach that PC from another device. For PCs you own or have permission to use.

**What you see when you connect is the stick's own Linux desktop, not the Windows (or other system) installed on the PC.**
The PC's internal drives are not opened.

**It only works when someone boots the PC from the stick.** Plugging it into a PC that is already running does nothing.
Phones, Macs with Apple chips and ARM PCs do not boot it.

## Make the stick

1. In GitHub, open **Actions > RustDesk stick**, pick the newest green run on `main`, and download the
   `rustdesk-stick-image` artifact (kept 30 days; **Run workflow** makes a new one). Unzip it.
2. Write `rustdesk-stick-amd64.img.xz` to a USB stick (4 GB or more) with
   [balenaEtcher](https://etcher.balena.io/), Raspberry Pi Imager ("Use custom") or Rufus. **Everything on the stick is erased.**
3. Unplug and plug the stick back in. A drive called `RUSTDESKUSB` appears. Edit `rustdesk-stick.conf` on it.

On Linux you can check the download with `sha256sum -c rustdesk-stick-amd64.img.xz.sha256`.

## Settings (`rustdesk-stick.conf`)

| Setting | Meaning |
|---|---|
| `password` | 10 characters or more. Empty: a new one is made at each start and shown on the PC's screen |
| `server` | Your own RustDesk ID server (`host` or `host:port`). Empty: RustDesk's public servers |
| `key` | That server's public key (`id_ed25519.pub`). Needed with `server` |
| `relay` | Only if the relay server is at a different address |
| `wifi_name`, `wifi_password` | For Wi-Fi. A network cable needs no setting |

A server on your home network is only reachable from outside if you have made it reachable (for example by port forwarding or a VPN).

**Anyone who holds the stick can read this file.** Use a password you use nowhere else, and never commit a filled-in file.

## Start a PC from it

1. Plug in the stick and restart the PC.
2. Open the boot menu (often F12, F11, F9 or Esc) and pick the USB stick.
3. Wait for the window that says **REMOTE ACCESS IS ON**. It shows the ID.
4. On your other device, open RustDesk, enter the ID, then the password. With your own server, set the same server and key there too.

The window has buttons to turn remote access off, join Wi-Fi, open a terminal and shut down.

If Secure Boot refuses the stick, allow the "Microsoft third-party UEFI certificate" in the firmware settings, or turn Secure Boot
off. If the screen stays black, choose **safe graphics** in the boot menu.

## How it behaves

- Only the permanent password gets in. Click-to-accept is off.
- If the settings file has a mistake, or RustDesk does not confirm those rules, remote access stays off and the screen says why.
- The stick keeps one RustDesk ID in its `rustdesk-identity` folder, so it is the same on any PC. That folder holds the private
  key: treat a lost stick as compromised, change the password, and rewrite the stick.
- The screen and the PC are kept from sleeping. No SSH server or other service is started for incoming connections.
- The image holds no ID, key, password or server address.

## What has and has not been tested

CI builds the image and boots it in QEMU as a USB drive (`tests/boot_test.py`): UEFI with Secure Boot and older BIOS boot,
registration with a private RustDesk server, a real RustDesk client connecting with the password, a wrong password being refused,
the same ID after a restart, and remote access staying off with a bad settings file.

Not tested: any real PC, real Wi-Fi adapters, particular graphics cards, a PC with no monitor attached, connections across the
internet, RustDesk's public servers, and writing the image from Windows. RustDesk's screen sharing here uses X11, not Wayland.

The image is not updated in place. Download a new build to get Debian security fixes or a newer RustDesk (pinned in `versions.env`).

## Build it yourself

On Debian 13 or Ubuntu 24.04 with a Debian-capable `debootstrap`:

```sh
sudo apt-get install debootstrap debian-archive-keyring squashfs-tools mtools dosfstools fdisk syslinux syslinux-common xz-utils curl
sudo ./rustdesk-stick/build.sh            # image in out/rustdesk-stick/
```

On Ubuntu, use the Debian `debootstrap` and `debian-archive-keyring` packages pinned in `.github/workflows/rustdesk-stick.yml`.

## Why it is separate from the VictorLinux image

The VictorLinux image is a large AI workstation that asks you to set the RustDesk password again after each temporary start and
never turns remote access on by itself. This stick does one thing and turns it on at boot, so it is its own small image. It
reuses VictorLinux's password and server checks (`victorrustdeskv.py`).

RustDesk is AGPL-3.0 and is shipped unmodified from the release named in `versions.env`; its source is at
github.com/rustdesk/rustdesk. Debian packages keep their own licences (`/usr/share/doc/*/copyright` in the image).
