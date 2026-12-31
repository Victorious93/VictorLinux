#!/usr/bin/env bash
# Build the RustDesk stick image.  Usage: sudo ./build.sh [OUTDIR]
# Needs root, debootstrap (with trixie support), the Debian archive keyring, mksquashfs, mtools, dosfstools, syslinux,
# xz and internet access (build time only). The image holds no ID, key, password or server address.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=versions.env
. "$HERE/versions.env"
OUT="${1:-$HERE/../out/rustdesk-stick}"
WORK="${WORK:-/var/tmp/rustdesk-stick}"
[ "$(id -u)" -eq 0 ] || { echo "must run as root" >&2; exit 1; }
for t in debootstrap mksquashfs mcopy mkfs.vfat sfdisk syslinux xz curl; do
  command -v "$t" >/dev/null || { echo "missing prerequisite: $t" >&2; exit 1; }
done

root="$WORK/root"; stage="$WORK/stage"
unmount_all() { for m in dev/pts dev proc sys; do mountpoint -q "$root/$m" && umount -l "$root/$m" || true; done; }
trap unmount_all EXIT
unmount_all
rm -rf "$root" "$stage"
mkdir -p "$root" "$stage/live" "$stage/EFI/BOOT" "$stage/EFI/debian" "$stage/syslinux" "$OUT"

debootstrap --variant=minbase --arch=amd64 --components=main,non-free-firmware "$DEBIAN_SUITE" "$root" "$DEBIAN_MIRROR"
mount -t proc proc "$root/proc"; mount -t sysfs sys "$root/sys"; mount --bind /dev "$root/dev"; mount --bind /dev/pts "$root/dev/pts"
# Nothing may start inside the build chroot.
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"; chmod 0755 "$root/usr/sbin/policy-rc.d"
{
  echo "deb $DEBIAN_MIRROR $DEBIAN_SUITE main non-free-firmware"
  echo "deb $DEBIAN_MIRROR $DEBIAN_SUITE-updates main non-free-firmware"
  echo "deb $DEBIAN_SECURITY_MIRROR $DEBIAN_SUITE-security main non-free-firmware"
} > "$root/etc/apt/sources.list"

in_root() { DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 chroot "$root" "$@"; }
in_root apt-get update
in_root apt-get -y dist-upgrade
mapfile -t packages < <(grep -v -e '^#' -e '^$' "$HERE/packages.list")
in_root apt-get install -y --no-install-recommends "${packages[@]}"

# RustDesk: pinned, checksummed .deb. Its postinst starts its own unit, which is not wanted here.
curl -fsSL --proto '=https' --tlsv1.2 -o "$root/tmp/rustdesk.deb" "$RUSTDESK_DEB_URL"
echo "$RUSTDESK_DEB_SHA256  $root/tmp/rustdesk.deb" | sha256sum -c -
printf '#!/bin/sh\nexit 0\n' > "$root/usr/local/sbin/systemctl"; chmod 0755 "$root/usr/local/sbin/systemctl"
in_root apt-get install -y --no-install-recommends /tmp/rustdesk.deb
rm -f "$root/usr/local/sbin/systemctl" "$root/tmp/rustdesk.deb"
test -x "$root/usr/bin/rustdesk" || test -L "$root/usr/bin/rustdesk"

cp -a --no-preserve=ownership "$HERE/rootfs/." "$root/"
# the same password and server checks VictorLinux uses
install -m 0644 "$HERE/../debian-edition/config/includes.chroot_after_packages/usr/local/lib/victorlinux/victorrustdeskv.py" \
  "$root/usr/local/lib/rustdesk-stick/victorrustdeskv.py"
chmod 0755 "$root/usr/local/lib/rustdesk-stick/stick.py" "$root/usr/local/bin/rustdesk-stick-screen"
sed 's|^ExecStop=pkill|ExecStop=/usr/bin/pkill|' "$root/usr/share/rustdesk/files/systemd/rustdesk.service" \
  > "$root/etc/systemd/system/rustdesk.service"
rm -f "$root/usr/lib/systemd/system/rustdesk.service"

in_root useradd -m -s /bin/bash -G video,audio,netdev remote
in_root passwd -l remote
in_root systemctl enable NetworkManager.service lightdm.service rustdesk-stick.service
in_root systemctl disable rustdesk.service
in_root systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
in_root systemctl set-default graphical.target
echo rustdesk-stick > "$root/etc/hostname"
echo LANG=C.UTF-8 > "$root/etc/default/locale"
printf '127.0.0.1 localhost\n127.0.1.1 rustdesk-stick\n' > "$root/etc/hosts"

in_root update-initramfs -u
# shellcheck disable=SC2016
in_root dpkg-query -W -f='${Package} ${Version}\n' > "$OUT/packages.txt"
in_root apt-get clean
# nothing per-machine may ship in the image
rm -rf "$root/usr/sbin/policy-rc.d" "$root/root/.config/rustdesk" "$root/home/remote/.config/rustdesk" "$root"/var/lib/apt/lists/*
: > "$root/etc/machine-id"
rm -f "$root/var/lib/dbus/machine-id"; ln -s /etc/machine-id "$root/var/lib/dbus/machine-id"
unmount_all

cp "$(ls -1 "$root"/boot/vmlinuz-* | sort -V | tail -1)" "$stage/live/vmlinuz"
cp "$(ls -1 "$root"/boot/initrd.img-* | sort -V | tail -1)" "$stage/live/initrd.img"
mksquashfs "$root" "$stage/live/filesystem.squashfs" -comp xz -noappend -no-progress
cp "$root/usr/lib/shim/shimx64.efi.signed" "$stage/EFI/BOOT/BOOTX64.EFI"
cp "$root/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed" "$stage/EFI/BOOT/grubx64.efi"
cp "$root/usr/lib/shim/mmx64.efi.signed" "$stage/EFI/BOOT/mmx64.efi"
cp "$HERE/boot/grub.cfg" "$stage/EFI/debian/grub.cfg"
cp "$HERE/boot/syslinux.cfg" "$stage/syslinux/syslinux.cfg"
cp "$HERE/rustdesk-stick.conf" "$stage/rustdesk-stick.conf"

img="$OUT/rustdesk-stick-amd64.img"
"$HERE/make-image.sh" "$stage" "$img"
xz -T0 -f "$img"
( cd "$OUT" && sha256sum rustdesk-stick-amd64.img.xz > rustdesk-stick-amd64.img.xz.sha256 )
ls -l "$OUT"
