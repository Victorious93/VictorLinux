# Setup Buddy (Offline Partner Setup Guide)

Setup Buddy is a toggleable, standalone panel in the Arch edition web Control Center (`127.0.0.1` only) that walks a non-technical user step by step through setting up and testing the Victorious stack on the partner PC.

## Target hardware

- **OS:** Ubuntu 24.04
- **CPU:** AMD Ryzen 5 5500
- **GPU:** AMD Radeon RX 6800 XT 16 GB (`gfx1030`)
- **RAM:** 16 GB
- **GPU path:** Vulkan is the primary GPU backend; ROCm is experimental.

## Toggleable and standalone

Setup Buddy is **off by default**. Turning it on persists the toggle locally and opens the 8-step guide, self-test panel, and offline helper. Turning it off hides the panel and stops all Setup Buddy activity. Core VictorLinux features (boot, storage, local AI, fleet) do not depend on Setup Buddy.

## Steps covered

The steps mirror `tools/partner-setup/` (`install.sh`, `verify.sh`, `report.sh`, `RUNBOOK.md`):

1. **PC checks** — OS (Ubuntu 24.04) and RX 6800 XT PCI detection.
2. **AMD driver, Vulkan & ROCm** — `amdgpu` kernel module, Vulkan device check (primary), ROCm `gfx1030` check (experimental).
3. **Python environment** — Python 3 and isolated partner virtual environment.
4. **Model runtime (llama.cpp)** — Local `llama-server` binary (Vulkan build preferred).
5. **Clone Victorious repos** — Clones the 5 public repositories in `tools/partner-setup/repos.txt` (`VictorLinux`, `VictorBots`, `victorsms`, `droidcommand-AI`, `VictorSuite`). No private repos and no tokens.
6. **Download small local model** — Official Apache-2.0 `Qwen3-0.6B-Q8_0.gguf` (default) or `Qwen3-1.7B-Q8_0.gguf` with SHA-256 verification.
7. **Phone pairing (USB debugging)** — USB debugging + `adb devices` authorization check (does not flash phones or claim full Model Link pairing).
8. **Run self-test & report** — Local `127.0.0.1` model test prompt, PASS / WARNING / FAIL summary, and redacted report (no passwords, tokens, or phone serial numbers).

## PASS / WARNING / FAIL and the ROCm rule

- **PASS:** Check succeeded.
- **WARNING:** Non-blocking note; does not fail the overall run.
- **FAIL:** Check requires a fix before overall status is PASS.
- **ROCm WARNING rule:** A failed ROCm/`gfx1030` check is classified as **WARNING** (not FAIL) when both the **Vulkan** check and the **local model answer** check pass. If Vulkan or the model answer fails, a failed ROCm check stays **FAIL**.

## Local small-model brain (honest status today)

- **Live inference path:** When a local `llama-server` is running on `127.0.0.1` (either managed by the Control Center on its private loopback upstream port or a standalone partner `llama-server` on loopback configured via `VICTOR_SETUP_BUDDY_MODEL_URL`), Setup Buddy sends the active step context, redacted check results, and the user's question to `/v1/chat/completions` over loopback only with `ProxyHandler({})` (no proxy, no cloud fallback, no telemetry).
- **Task-adapter / package status (PR #247):** `task_adapter.py` (LoRA task-adapter build pipeline) and `model_package.py` (signed Ed25519 model package format) are installed in `airootfs/usr/local/lib/victorlinux/`. A separate always-on multi-adapter small-model broker daemon is **not yet built** — today Setup Buddy talks directly to local `llama-server` on `127.0.0.1`.
- **Offline deterministic fallback:** When no local model is running, Setup Buddy states clearly that the local model is not running and answers using deterministic built-in guidance from `setup_buddy_steps.json` keyed to the current step and the latest check results.

## Shared step contract for the companion phone guide bot

All step definitions, target hardware metadata, command previews, confirmation flags, and troubleshooting hints live in:

- `airootfs/usr/local/lib/victorlinux/setup_buddy_steps.json` (also served locally at `GET /api/setup-buddy/steps`)

The file is versioned (`"schema_version": 1`) so the companion phone guide bot can consume the exact same step sequence, plain-English explanations, and ROCm/troubleshooting rules without drifting from the PC panel.

## Hard safety rules

- **No automatic downloads:** Every step that installs packages, clones repositories, or downloads a model previews its exact command first and requires explicit confirmation (`confirm: true`).
- **No disk formatting:** Setup Buddy never formats, partitions, or wipes drives, and never flashes phones or unlocks bootloaders.
- **Localhost only:** All `/api/setup-buddy/*` routes live under `cc_ext/setup_buddy.py` and inherit the Control Center's `127.0.0.1` bind, Host-header check, and per-session `X-Victor-Token` authentication.
