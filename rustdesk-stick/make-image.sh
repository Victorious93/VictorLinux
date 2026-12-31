#!/usr/bin/env bash
# Turn a staged folder into a bootable USB disk image: one FAT32 partition that Windows, macOS and Linux can open, so the
# settings file can be edited on the stick. Boots with UEFI (files under /EFI) and BIOS (syslinux). No root needed.
# Usage: make-image.sh STAGEDIR OUT.img
set -Eeuo pipefail
stage="$1"; img="$2"
start=2048                                   # first sector of the partition (1 MiB)
used_kb=$(du -sk --apparent-size "$stage" | cut -f1)
size_mb=$(( used_kb / 1024 + 200 ))          # free room for the identity folder and FAT overhead
[ "$size_mb" -ge 600 ] || size_mb=600
rm -f "$img"
truncate -s "$(( size_mb + 1 ))M" "$img"
printf 'label: dos\nstart=%s, type=c, bootable\n' "$start" | sfdisk -q "$img"
mkfs.vfat -F 32 -n RUSTDESKUSB --offset "$start" "$img" "$(( size_mb * 1024 ))" >/dev/null
MTOOLS_SKIP_CHECK=1 mcopy -i "$img@@$(( start * 512 ))" -s "$stage"/* ::/
for f in /usr/lib/syslinux/modules/bios/ldlinux.c32 /usr/lib/syslinux/mbr/mbr.bin; do
  [ -f "$f" ] || { echo "missing $f (apt install syslinux syslinux-common)" >&2; exit 1; }
done
MTOOLS_SKIP_CHECK=1 mcopy -o -i "$img@@$(( start * 512 ))" /usr/lib/syslinux/modules/bios/ldlinux.c32 ::/syslinux/ldlinux.c32
syslinux --offset "$(( start * 512 ))" --directory /syslinux --install "$img"
dd if=/usr/lib/syslinux/mbr/mbr.bin of="$img" bs=440 count=1 conv=notrunc status=none
echo "image: $img"
