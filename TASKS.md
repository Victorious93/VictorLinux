# Open Tasks (VictorLinux)

Concrete, self-contained tasks that coding agents (ChatGPT, Codex, Claude, Cursor) or contributors can pick up. Always check open PRs before starting a task, follow [`AGENTS.md`](AGENTS.md), and keep PRs focused and file-disjoint.

## Setup Buddy follow-ups

1. **Debian Tk Control Center port for Setup Buddy**
   - Port the toggleable Setup Buddy flow from Arch (`cc_ext/setup_buddy.py`, `web/ext/setup_buddy.html|js`) to the Debian edition Tk Control Center (`debian-edition/`), reusing `setup_buddy_steps.json` so both editions stay in sync.
   - Must keep dark neon theme (`#0B0F1A`, `#00E5FF`, `#FF2BD6`), default-off switch, ROCm WARNING rule, explicit confirmation before any download/install, and offline fallback.
2. **Real-hardware acceptance test on the partner PC (Ryzen 5 5500 + RX 6800 XT 16 GB, Ubuntu 24.04)**
   - Run `tools/partner-setup/install.sh`, `verify.sh`, and `report.sh` on real hardware, verify Vulkan inference speed and ROCm `gfx1030` behavior, and verify Setup Buddy's live checks against real `lspci`, `vulkaninfo`, `rocminfo`, and `adb`.
   - Record redacted results without claiming anything untested.
3. **Companion phone guide bot consuming `setup_buddy_steps.json`**
   - Wire the companion phone guide bot to read `airootfs/usr/local/lib/victorlinux/setup_buddy_steps.json` (schema v1) so phone and PC walkthroughs share one source of truth.
4. **Local multi-adapter small-model broker daemon (building on PR #247)**
   - PR #247 added `task_adapter.py` (LoRA build pipeline) and `model_package.py` (signed Ed25519 package validation). Build the optional loopback-only local broker service that loads validated small-model packages + task adapters on `127.0.0.1` and expose it to Setup Buddy and fleet clients.

## Fleet & Coordinator open items (from `FLEET_REMAINING_WORK.md` / `docs/FLEET_REMAINING_WORK.md`)

5. **Fix never-started requeue attempts-key defect (pinned by PR #244)**
   - Investigate and fix the scheduler defect where a requeued never-started job collides on the `attempts` key in mixed-fleet revoke scenarios (see `fleet/tests/` expected failure pinned in `2bf5fbe`).
6. **Network interruption recovery during multi-message worker exchange**
   - Extend Linux worker restart/recovery tests to cover mid-exchange network drops and verify idempotent completion without duplicate execution.
7. **Real removable-media workspace disappearance test**
   - Current workspace-disappearance tests simulate the fault; add a safe hardware/loopback validation procedure for removable USB/SD media.

## OS & Hardware acceptance items (from `docs/VICTORLINUX_REMAINING_WORK.md`)

8. **Physical-hardware boot and installed-OS acceptance (Arch & Debian)**
   - Live-boot CI passes in QEMU, but real bare-metal USB boot (UEFI + BIOS), persistent `VICTORDATA` survival across reboots, and Debian installer preview acceptance on real hardware remain open.
9. **Raspberry Pi edition real-hardware boot test**
   - `pi-edition/` builds cleanly in CI (`pi-headless`, `pi-desktop`) but has never been booted on physical Raspberry Pi hardware.
