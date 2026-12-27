# CLAUDE.md — VictorLinux

Orientation for Claude Code and other coding agents. Read this, then
[`ARCHITECTURE.md`](ARCHITECTURE.md). The phase plan and the rules every agent follows are in
[`docs/VICTORLINUX_REMAINING_WORK.md`](docs/VICTORLINUX_REMAINING_WORK.md) (P0–P2 backlog,
"Rules for every contributor and coding agent", "Recommended implementation order"). Fleet work is
tracked in [`FLEET_REMAINING_WORK.md`](FLEET_REMAINING_WORK.md) and
[`fleet/docs/REMAINING_WORK.md`](fleet/docs/REMAINING_WORK.md).

Part of the [Victorious Framework](https://victorious-framework.pages.dev) fleet. Written 2026-12-12
from `main` at `5037b21`.

## Purpose

VictorLinux is a bootable, private AI workstation: a live/persistent USB OS (also an installer
preview) that runs llama.cpp on the PC's own hardware with no telemetry, no automatic downloads and no
cloud fallback, uses models and files from drives the owner already has, and can optionally act as
the fleet coordinator for 3–4 phones. It is a fork of `sasha0552/ToriLinux` (archiso). MIT licence.

## Status

No release has been published. ISOs and images are CI artifacts only. Live-boot CI passes for the
Arch ISO; physical-hardware and installed-OS acceptance are still open (remaining-work P1/P2).
Another agent is pushing fleet-terminal work today (`auto/` branches): check open PRs first.

## Editions and build

| Edition | Where | Build |
|---|---|---|
| Arch portable (main) | repo root: `profiledef.sh.jinja2`, `packages.x86_64.jinja2`, `pacman.conf.jinja2`, `airootfs/`, `efiboot/`, `syslinux/` | `scripts/build.sh PLATFORM TYPE [--packs a,b] [--no-rustdeskv]`, e.g. `scripts/build.sh amd gui`. PLATFORM `amd` (Vulkan), `universal`/`cuda` (adds NVIDIA), `rocm` (experimental HIP). TYPE `headless`, `gui`, `empty`. |
| Debian portable and installer preview | `debian-edition/` | `debian-edition/build.sh`; see `debian-edition/README.md`, `docs/INSTALL_PREVIEW.md` |
| Raspberry Pi (arm64, headless/desktop) | `pi-edition/` | `pi-edition/build.sh`; never booted on hardware |

Building needs internet; the image runs offline. Pinned sources: `scripts/prepare-sources.sh`.
Boot media: `scripts/make-usb.sh` (`list`, `plan`, `write --confirm-serial`, `update`); it erases the
target, so never run `write` without an explicit owner request.

## Tests and CI

```sh
python3 -m pytest tests                       # main suite (pytest; see conftest.py)
python3 -m unittest discover -s fleet/tests -v # fleet coordinator, workers, client API
node tests/browser_ui.js                       # Control Center browser checks (see validate.yml)
```

- `validate.yml` ("Validate"): renders every profile, shellchecks scripts, Python suites, four
  simulated phones, fleet client API (TLS + SQLite), agent gateway + MCP smoke, dev workspace,
  coordinator SQLite recovery, draft retry/offer safety, node and installer preflight, browser checks.
  A guard step fails Validate when a `fleet/tests/test_*.py` file is not named in any workflow, so add a new
  fleet test file to `validate.yml` in the same PR.
- `build-iso.yml` ("Build ISO"): Arch ISO build plus boot test, on PRs that touch image files and on
  manual dispatch (profile inputs). Large packs need a self-hosted runner.
- `debian-iso.yml`, `pi-image.yml`: Debian ISO and Pi image builds.

Read `.github/workflows/validate.yml` for the exact commands before claiming a check passes.

## Rules (from the remaining-work doc and the code; do not weaken)

1. Default-off services: remote access, API, mesh, fleet, hotspot and phone input stay off until the
   owner turns them on. The Control Center admin UI binds `127.0.0.1` only.
2. One fleet coordinator (`fleet/victorfleet`). Extend it; never start a second one.
3. Never mount, write or erase a disk the owner did not choose; no secrets in Git; strict host-key and
   certificate pinning; no unreviewed remote execution. Linux worker jobs are read-only and bounded.
4. Record requested / implemented / built / tested / merged / physically verified separately, with
   PR, SHA and CI run. A fixture or live-boot test never closes a physical-hardware gate.
5. Keep the standalone editions working without the fleet, and keep the owner's Ubuntu install
   untouched until release gates pass.

## Working method

Focused branch and PR per item; update `docs/VICTORLINUX_REMAINING_WORK.md` (and the manual) in the
same PR when a milestone changes. Merge only on completed, green required checks for the exact head.

---
_Victorious Framework · VictorLinux_

## Standing documentation rule

Whenever you add a feature, add new code, or merge a PR that changes behavior in this repo, you MUST:

1. Update this repo's README to mirror the change, so a reader knows what the project does now.
2. Record the change for the Fleet Guide handbook (the offline fleet to-do manual maintained by the Fleet Guide bot), so the handbook stays current.

Shared fleet standard: [victorious-fleet CLAUDE.md](https://github.com/Victorious93/victorious-fleet/blob/main/CLAUDE.md) and [fleet-manifest ROADMAP.md](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md).
