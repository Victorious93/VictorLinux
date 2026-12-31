#!/usr/bin/env bash
# VictorLinux (Debian edition) local build entry point.
# Usage: sudo ./build.sh [--profile amd|nvidia] [--workdir DIR] [--out DIR] [--clean] [--no-rustdeskv] [--installer-preview]
# Requires root, Debian live-build (>= 20250505) and ~20 GiB free disk, 8 GiB RAM recommended, internet (BUILD time only).
set -Eeuo pipefail
trap 'echo "build.sh: FAILED at line $LINENO (exit $?)" >&2' ERR

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILE=amd; WORKDIR=/var/tmp/victorlinux-build; OUT="$HERE/../out/debian"; CLEAN=0; INSTALLER=none; SUFFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="$2"; shift 2;;
    --workdir) WORKDIR="$2"; shift 2;;
    --out) OUT="$2"; shift 2;;
    --clean) CLEAN=1; shift;;
    --installer-preview) INSTALLER=live; SUFFIX="-installer-preview"; shift;;
    --no-rustdeskv) VICTOR_RUSTDESKV=0; shift;;
    -h|--help) sed -n '2,5p' "${BASH_SOURCE[0]}"; exit 0;;
    *) echo "unknown option: $1" >&2; exit 2;;
  esac
done
case "$PROFILE" in amd|nvidia) ;; *) echo "profile must be amd or nvidia" >&2; exit 2;; esac
[ "$(id -u)" -eq 0 ] || { echo "must run as root (live-build uses chroot/mount)" >&2; exit 1; }

# shellcheck source=versions.env
_mirror_override="${DEBIAN_MIRROR:-}"; _sec_override="${DEBIAN_SECURITY_MIRROR:-}"
set -a; . "$HERE/versions.env"; set +a
[ -n "$_mirror_override" ] && DEBIAN_MIRROR="$_mirror_override"
[ -n "$_sec_override" ] && DEBIAN_SECURITY_MIRROR="$_sec_override"   # e.g. a local mirror/cache you control
for t in lb debootstrap xorriso mksquashfs git sha256sum; do
  command -v "$t" >/dev/null || { echo "missing prerequisite: $t (apt install live-build debootstrap xorriso squashfs-tools git)" >&2; exit 1; }
done
have="$(dpkg-query -W -f='${Version}' live-build 2>/dev/null || true)"
echo "live-build $have (pinned reference: $LIVE_BUILD_VERSION)"
avail_kb=$(df -Pk "$(dirname "$WORKDIR")" | awk 'NR==2{print $4}')
[ "$avail_kb" -gt $((18*1024*1024)) ] || { echo "need >= 18 GiB free in $(dirname "$WORKDIR")" >&2; exit 1; }

[ "$CLEAN" -eq 1 ] && rm -rf "$WORKDIR"
mkdir -p "$WORKDIR" "$OUT"; OUT="$(cd "$OUT" && pwd)"
cd "$WORKDIR"
[ -d config ] && lb clean --purge >/dev/null 2>&1 || true
rm -rf config auto

lb config noauto \
  --mode debian --distribution "$DEBIAN_SUITE" --architectures amd64 \
  --archive-areas "main contrib non-free non-free-firmware" \
  --parent-archive-areas "main contrib non-free non-free-firmware" \
  --mirror-bootstrap "$DEBIAN_MIRROR" --mirror-chroot "$DEBIAN_MIRROR" --mirror-binary "$DEBIAN_MIRROR" \
  --mirror-chroot-security "$DEBIAN_SECURITY_MIRROR" --mirror-binary-security "$DEBIAN_SECURITY_MIRROR" \
  --security true --updates true \
  --binary-images iso-hybrid --bootloaders "grub-efi,syslinux" --firmware-chroot false \
  --debian-installer "$INSTALLER" --debian-installer-gui true --iso-volume "VICTORLINUX" --iso-application "VictorLinux" \
  --iso-publisher "Victorious / Victorious Framework" \
  --image-name "$IMAGE_NAME" --apt-indices false --apt-recommends false \
  --win32-loader false --memtest none --checksums none \
  --linux-flavours amd64 --compression xz \
  --bootappend-live "boot=live components noroot username=victor hostname=victorlinux locales=en_US.UTF-8 keyboard-layouts=us timezone=UTC nopersistence quiet"

# static config tree
cp -a "$HERE/config/package-lists/." config/package-lists/
cp -a "$HERE/config/hooks/live/." config/hooks/live/
mkdir -p config/includes.chroot_after_packages
cp -a "$HERE/config/includes.chroot_after_packages/." config/includes.chroot_after_packages/
if [ "$INSTALLER" = live ]; then
  echo "EXPERIMENTAL INSTALLER PREVIEW: disposable VM disks only; not for a primary PC."
  install -d config/includes.installer config/includes.chroot_after_packages/usr/share/victorlinux
  install -m 0644 "$HERE/installer-preview/preseed.cfg" config/includes.installer/preseed.cfg
  # Runs in Debian Installer before user-setup: drops the image's locked placeholder victor so user-setup creates the owner.
  install -D -m 0755 "$HERE/installer-preview/finish-install-05victor-owner" \
    config/includes.installer/usr/lib/finish-install.d/05victor-owner
  for tool in victor-install-finalize victor-installed-storage victor-installed-verify victor-installed-backup; do
    install -m 0755 "$HERE/installer-preview/$tool" "config/includes.chroot_after_packages/usr/local/lib/victorlinux/$tool"
  done
  printf "%s\n" experimental > config/includes.chroot_after_packages/usr/share/victorlinux/installer-preview
fi
# fleet coordinator: one shared implementation (fleet/), installed into this edition's tree at build time
"$HERE/../fleet/install.sh" config/includes.chroot_after_packages
# encrypted VICTORDATA: one implementation shared with the Arch edition
install -m 0755 "$HERE/../airootfs/usr/local/lib/victorlinux/victordatacrypt.py" \
  config/includes.chroot_after_packages/usr/local/lib/victorlinux/victordatacrypt.py
install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/model_advisor.py" \
  config/includes.chroot_after_packages/usr/local/lib/victorlinux/model_advisor.py
# model picker RAM-fit labels and the memory estimate behind them, shared with the Arch edition
for f in modelmem.py modelfit.py; do
  install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/$f" \
    "config/includes.chroot_after_packages/usr/local/lib/victorlinux/$f"
done
# encrypted-drive unlock/lock: one shared implementation (also used by the Arch edition)
install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/luksunlock.py" \
  config/includes.chroot_after_packages/usr/local/lib/victorlinux/luksunlock.py
# optional remote storage: one shared implementation (also used by the Arch edition)
install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/victorremote.py" \
  config/includes.chroot_after_packages/usr/local/lib/victorlinux/victorremote.py
# victorlinux_node_v1 GET /node report builder, shared with the Arch edition
install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/nodestatus.py" \
  config/includes.chroot_after_packages/usr/local/lib/victorlinux/nodestatus.py
# owner-local small-LLM LoRA/QLoRA pipeline, shared with the Arch edition
for f in finetune_dataset.py finetune_presets.py finetune_job.py finetune_export.py finetune_cli.py training_receipt.py model_package.py task_adapter.py; do
  install -m 0644 "$HERE/../airootfs/usr/local/lib/victorlinux/$f" \
    "config/includes.chroot_after_packages/usr/local/lib/victorlinux/$f"
done
if [ "$PROFILE" = nvidia ]; then
  cp config/package-lists/90-nvidia.list.chroot.nvidia config/package-lists/90-nvidia.list.chroot
fi
rm -f config/package-lists/*.nvidia
# pins visible inside the chroot hooks
install -d config/includes.chroot_after_packages/usr/share/victorlinux
cp "$HERE/versions.env" config/includes.chroot_after_packages/usr/share/victorlinux/versions.env
echo "$PROFILE" > config/includes.chroot_after_packages/usr/share/victorlinux/profile
# RustDeskV is built in by default; VICTOR_RUSTDESKV=0 (or --no-rustdeskv) leaves it out and the image still builds
if [ "${VICTOR_RUSTDESKV:-1}" = "0" ]; then echo "RUSTDESKV=0" >> config/includes.chroot_after_packages/usr/share/victorlinux/versions.env; fi
# Optional: build hosts behind a TLS-intercepting proxy. EXTRA_CA_BUNDLE=/path/ca.pem [BUILD_HTTPS_PROXY=url]
# The material is used only inside the chroot during the build and removed by hook 9999 (never shipped).
if [ -n "${EXTRA_CA_BUNDLE:-}" ]; then
  d=config/includes.chroot_after_packages/usr/share/victorlinux; install -d "$d"
  install -m 0644 "$EXTRA_CA_BUNDLE" "$d/build-ca.crt"
  { echo "export GIT_SSL_CAINFO=/usr/share/victorlinux/build-ca.crt SSL_CERT_FILE=/usr/share/victorlinux/build-ca.crt"
    [ -n "${BUILD_HTTPS_PROXY:-}" ] && echo "export https_proxy='$BUILD_HTTPS_PROXY' HTTPS_PROXY='$BUILD_HTTPS_PROXY'"
    true; } > "$d/build-env"; chmod 0600 "$d/build-env"
fi
# generated-file hygiene: executable bits + syntax checks before spending an hour building
"$HERE/scripts/check-sources.sh" config
# VictorLinux's own files go into the image as packages (victorlinux-core, plus victorlinux-installed for the installer
# preview) so an installed PC can later be updated in place with a newer .deb. live-build installs config/packages.chroot
# before copying the include tree and before the hooks. Version: commit time + commit, so newer commits sort higher.
if [ -z "${VICTOR_PKG_VERSION:-}" ]; then
  ct="$(git -c safe.directory='*' -C "$HERE/.." log -1 --format=%ct HEAD 2>/dev/null || date -u +%s)"
  sha="$(git -c safe.directory='*' -C "$HERE/.." rev-parse --short=10 HEAD 2>/dev/null || echo unknown)"
  VICTOR_PKG_VERSION="0.1~$(date -u -d "@$ct" +%Y%m%d%H%M%S)+g$sha"
fi
pkg_args=(--version "$VICTOR_PKG_VERSION")
[ "$INSTALLER" = live ] && pkg_args+=(--preview)
[ "${VICTOR_RUSTDESKV:-1}" = "0" ] && pkg_args+=(--no-rustdeskv)
install -d config/packages.chroot "$OUT/packages"; rm -f "$OUT"/packages/victorlinux-*.deb
python3 -I "$HERE/scripts/victor-pkg.py" config/includes.chroot_after_packages config/packages.chroot "${pkg_args[@]}"
cp -f config/packages.chroot/victorlinux-*.deb "$OUT/packages/"
# VictorCLI (victor, vl): a pinned release .deb, checked here and installed by live-build with the packages above. A package that
# a chroot hook installs exists only in the live image: the installer takes it off an installed PC. Hook 0280 checks the result.
vcli="config/packages.chroot/victor-cli_${VICTORCLI_VERSION}_amd64.deb"
curl -fsSL --proto '=https' --tlsv1.2 -o "$vcli" \
  "$VICTORCLI_REPO/releases/download/$VICTORCLI_TAG/victor-cli_${VICTORCLI_VERSION}_amd64.deb" \
  || { rm -f "$vcli"; echo "VictorCLI download failed ($VICTORCLI_REPO release $VICTORCLI_TAG)" >&2; exit 1; }
got="$(sha256sum "$vcli" | cut -d' ' -f1)"
[ "$got" = "$VICTORCLI_DEB_SHA256_AMD64" ] \
  || { rm -f "$vcli"; echo "VictorCLI checksum mismatch: got $got, pinned $VICTORCLI_DEB_SHA256_AMD64" >&2; exit 1; }

log="$OUT/build-$(date -u +%Y%m%dT%H%M%SZ).log"
echo "build log: $log"
if [ "${VICTOR_SCCACHE:-0}" = 1 ]; then
  # Opt-in compiler cache. live-build deletes the chroot after the squashfs is made and cannot bind-mount host paths into it,
  # so the build is split: lb bootstrap + lb chroot (hooks compile with the staged wrapper), then harvest the cache and SCRUB the
  # chroot (verified by check-clean, build fails on any leak) BEFORE lb binary builds the squashfs. Default path (below) is unchanged.
  SS="$HERE/../scripts/sccache-stage.sh"
  "$SS" stage config/includes.chroot_after_packages
  set +e
  { lb bootstrap && lb chroot; } 2>&1 | tee "$log"; rc=${PIPESTATUS[0]}
  set -e
  "$SS" harvest chroot || true
  rm -rf chroot/usr/local/lib/victor-build chroot/var/cache/victor-sccache chroot/root/.config/sccache
  "$SS" check-clean chroot || { echo "compiler-cache material would leak into the ISO; aborting" >&2; exit 1; }
  rm -rf config/includes.chroot_after_packages/usr/local/lib/victor-build config/includes.chroot_after_packages/var/cache/victor-sccache
  if [ "$rc" -eq 0 ]; then set +e; lb binary 2>&1 | tee -a "$log"; rc=${PIPESTATUS[0]}; set -e; fi
else
  set +e; lb build 2>&1 | tee "$log"; rc=${PIPESTATUS[0]}; set -e
fi
[ "$rc" -eq 0 ] || { echo "lb build failed (rc=$rc); see $log" >&2; exit "$rc"; }

iso="$(ls -1 "$WORKDIR"/*.iso | head -1)"
[ -f "$iso" ] || { echo "no ISO produced" >&2; exit 1; }
final="$OUT/${IMAGE_NAME}-debian-${DEBIAN_SUITE}-${PROFILE}-amd64${SUFFIX}-$(date -u +%Y%m%d).iso"
cp -f "$iso" "$final"
( cd "$OUT" && sha256sum "$(basename "$final")" > "$(basename "$final").sha256" )
"$HERE/scripts/gen-manifest.sh" "$WORKDIR" "$final" "$PROFILE" "$log" > "$final.manifest.json"
echo "ISO:      $final"; cat "$final.sha256"; echo "MANIFEST: $final.manifest.json"
