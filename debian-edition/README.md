# VictorLinux — Debian edition

A Debian 13 ("trixie", stable) **custom live distribution** with optional Kali tooling, derived from the ToriLinux idea
(upstream: [sasha0552/ToriLinux](https://github.com/sasha0552/ToriLinux), Arch-based; its renamed VictorLinux edition lives in the repository root).
Debian edition and fork modifications: **Victorious / Victorious Framework**. See `../NOTICE`.

Goal: a portable, offline AI workstation on a USB drive — Xfce desktop, llama.cpp with a Vulkan GPU backend (AMD RX 6800 XT
target, detected at runtime), persistent models/settings/work, Android + network tools, an authenticated OpenAI-compatible endpoint,
and an optional isolated Kali container.

> Variants: this release ships the **GUI** variant only. Headless variants for both the Debian and the Arch edition are planned — see [docs/ROADMAP.md](docs/ROADMAP.md).

> Storage: the Arch edition (repository root) can now use the PC's internal SSD and any external drive for models and files in addition to the boot stick, and has a GPT-capable boot-media tool for multi-terabyte drives ([docs/storage.md](../docs/storage.md)). The Debian edition keeps its `VICTORDATA` layout and does **not** have these features yet.

## What is in the image (runtime dependencies, no network needed)

| Area | Included |
|---|---|
| Base | Debian trixie, kernel `linux-image-amd64` (6.12 LTS series), `firmware-amd-graphics`, `-linux-free`, `-misc-nonfree`, `-realtek`, `-iwlwifi`, CPU microcode |
| Desktop | Xorg, Xfce 4.20, LightDM autologin to the unprivileged `victor` user, Firefox ESR; **always dark** (Adwaita-dark GTK, terminal, greeter, rounded Control Center tabs and chat browser). `victor-theme apply` enforces dark at login and ignores older light preferences; `victor-theme status` reports `dark` |
| Inference | llama.cpp (pinned commit, see `versions.env`): **Vulkan** (Mesa RADV) + **CPU** (all x86-64 variants, chosen at runtime), HTTPS support compiled in, built-in download disabled. The gateway also answers the Ollama-style `/api/tags`, `/api/chat`, `/api/generate` and `/api/version` (text only, not real Ollama) for Ollama-only clients |
| Control | `victor-control` (Tk GUI, including a **Linked devices** tab for Model Link named keys), `victor-ctl` (CLI behind it, including `hw recommend` for estimated model-fit advice and `link` for local key admin), `victor-priv` (single validated root helper), first-run wizard |
| Dev/diag | git, Python 3 (+venv, pipx, pip), gcc/make, ADB, Fastboot, Nmap, Wireshark, tcpdump, VictorCLI (`victor`, `vl`; pinned release `.deb`, uses the built-in runtime on 127.0.0.1, no Ollama) |
| Containers | rootless Podman for the **optional** Kali environment (no Kali repos on the host) |

**Not included:** model weights (supply GGUF files yourself), ROCm/HIP (experimental, see [docs/GPU.md](docs/GPU.md)), image-generation apps
(ComfyUI/InvokeAI/SD.Next from the Arch edition are *not yet ported*, see [docs/PACKS.md](docs/PACKS.md)), Kali image (optional pack), Tailscale/Headscale client.

| Needs network | Everything else works offline |
|---|---|
| Building the ISO; fetching Ventoy; optional Kali download; optional model downloads you perform yourself; optional VPN client install | Boot, first-run, importing models from USB/disk, inference, local chat, API, Control Center, dev tools |

No telemetry, no cloud inference and no online fallback exist in the image; no service updates anything at boot (apt timers are masked).

## Permanent installation (experimental)

The optional `--installer-preview` build includes Debian Installer's live installation mode. It is **VM-only** until permanent boot, security and hardware tests pass. The default portable build is unchanged. See [INSTALL_PREVIEW.md](docs/INSTALL_PREVIEW.md).

VictorLinux's own files ship as packages (`victorlinux-core`, and `victorlinux-installed` in preview builds) so an installed PC can later be updated in place with a newer build's `.deb`. See [UPDATES.md](docs/UPDATES.md).

## Optional Debian tools

- **Model fit labels:** the **Models** tab marks each imported model **Fits**, **Tight** or **Won't fit** for this PC's free memory (graphics memory when a card with its own memory is used), at the saved context length. It warns on a model that won't fit and asks before loading it. Also `victor-ctl model fit`. Estimates, not a load test.
- **Security switches:** kernel hardening, Wi-Fi MAC privacy, AppArmor, and automatic security updates. See [SECURITY.md](docs/SECURITY.md).
- **Virus scan (ClamAV):** scan your files on demand from the Security tab or `victor-security virus-scan`. Reads only, never deletes; virus definitions download only when you press Update. Very large files are not checked, and the report says which files were skipped or could not be read. See [SECURITY.md](docs/SECURITY.md).
- **WireGuard:** import a WireGuard config file or QR picture for a VPN you already run. VictorLinux does not run a VPN server here. See [VPN.md](docs/VPN.md).
- **Router:** OpenWrt router status from the Control Center **Router** tab or `victor-router status`, plus optional safe changes: a Wi-Fi radio, a Wi-Fi network or a VPN interface on or off, and the router undoes each change by itself after 2 minutes unless you keep it. In the **Router** tab, **Safe changes (optional)** has **Show switches**, **Turn on** or **Turn off**, then a 2-minute countdown with **Keep change** and **Undo now**. The same changes work from a terminal with `victor-router switches`, `change`, `keep` and `undo`. See [ROUTER.md](docs/ROUTER.md).

## Quick start

```sh
sudo ./build.sh                       # see docs/BUILD.md (≈20 GiB disk, 8 GiB RAM recommended)
./scripts/fetch-ventoy.sh /opt/ventoy # verified download of the pinned Ventoy
sudo ./scripts/provision-usb.py list --iso ../out/debian/*.iso
sudo ./scripts/provision-usb.py plan --device /dev/sdX --iso ../out/debian/VictorLinux-*.iso   # shows computed layout
sudo ./scripts/provision-usb.py write --device /dev/sdX --iso ... --confirm 'ERASE <identity from plan>'
sudo ./scripts/provision-usb.py update --device /dev/sdX --iso NEW.iso --confirm 'UPDATE <identity>'  # add an ISO, data untouched
sudo ./scripts/provision-usb.py verify --device /dev/sdX                                             # read-only check
```

Choose the ISO in Ventoy. Before the desktop opens, the text console lets you set the owner password or approve credentials already saved on the data drive. Press Enter to skip and leave the owner account locked for this boot. The desktop then opens automatically.
Details: [docs/USB.md](docs/USB.md), [docs/PERSISTENCE.md](docs/PERSISTENCE.md).

## Documents
[BUILD](docs/BUILD.md) · [USB](docs/USB.md) · [PERSISTENCE](docs/PERSISTENCE.md) · [GPU](docs/GPU.md) · [ENDPOINT / DroidCommand-AI](docs/ENDPOINT.md) · [KALI](docs/KALI.md) · [SECURITY](docs/SECURITY.md) · [VPN](docs/VPN.md) · [Remote storage (optional)](docs/REMOTE_STORAGE.md) · [PACKS & parity with Arch](docs/PACKS.md) · [ROADMAP](docs/ROADMAP.md) · [CURRENT SOURCE TEST REPORT](../docs/2026-11-14-victorlinux-testing.md)
