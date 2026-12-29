# Setup Buddy (Offline VictorLinux Setup Guide)

Setup Buddy is a toggleable, standalone panel in the Arch edition web Control Center (`127.0.0.1` only) that walks through setting up and testing VictorLinux on this PC, one step at a time, in plain English.

## GPU backends

- **Vulkan** is the primary GPU path.
- **ROCm/HIP** is an experimental second path for some AMD cards.
- A PC with no usable GPU can still run models on the CPU.

## Toggleable and standalone

Setup Buddy is **off by default**. Turning it on persists the toggle locally and opens the 5-step guide, self-test panel, and offline helper. Turning it off hides the panel and stops all Setup Buddy activity. Core VictorLinux features (boot, storage, local AI, fleet) do not depend on Setup Buddy.

## Steps covered

1. **PC and hardware checks** — `victor-hardware`: the running operating system and any graphics card.
2. **GPU driver, Vulkan & ROCm** — `victor-check`: loaded graphics driver, Vulkan device check (primary), ROCm check (experimental). Read-only.
3. **Model runtime (llama.cpp)** — `victor-diag`: the `llama-server` builds shipped with VictorLinux (CPU and Vulkan, optional CUDA/HIP).
4. **Choose a local model** — use a GGUF model already on one of your drives, or import one with `victor-model-import FILE.gguf`. A download happens only if you choose one and confirm.
5. **Run self-test** — local `127.0.0.1` model test prompt, PASS / WARNING / FAIL summary.

There is no repository-cloning step. Setup Buddy never clones repositories.

## PASS / WARNING / FAIL and the ROCm rule

- **PASS:** Check succeeded.
- **WARNING:** Non-blocking note; does not fail the overall run.
- **FAIL:** Check requires a fix before overall status is PASS.
- **ROCm WARNING rule:** A failed ROCm check is classified as **WARNING** (not FAIL) when both the **Vulkan** check and the **local model answer** check pass. If Vulkan or the model answer fails, a failed ROCm check stays **FAIL**.

## Local small-model brain (honest status today)

- **Live inference path:** When a local `llama-server` is running on `127.0.0.1` (either managed by the Control Center on its private loopback upstream port or a standalone `llama-server` on loopback configured via `VICTOR_SETUP_BUDDY_MODEL_URL`), Setup Buddy sends the active step context, check results, and the user's question to `/v1/chat/completions` over loopback only with `ProxyHandler({})` (no proxy, no cloud fallback, no telemetry).
- **Task-adapter / package status (PR #247):** `task_adapter.py` (LoRA task-adapter build pipeline) and `model_package.py` (signed Ed25519 model package format) are installed in `airootfs/usr/local/lib/victorlinux/`. A separate always-on multi-adapter small-model broker daemon is **not yet built** — today Setup Buddy talks directly to local `llama-server` on `127.0.0.1`.
- **Offline deterministic fallback:** When no local model is running, Setup Buddy states clearly that the local model is not running and answers using deterministic built-in guidance from `setup_buddy_steps.json` keyed to the current step and the latest check results.

## Step file

All step definitions, command previews, confirmation flags, and troubleshooting hints live in:

- `airootfs/usr/local/lib/victorlinux/setup_buddy_steps.json` (also served locally at `GET /api/setup-buddy/steps`)

The file is versioned (`"schema_version": 2`).

## Hard safety rules

- **No automatic downloads:** Every step that imports or downloads a model previews its exact command first and requires explicit confirmation (`confirm: true`). Setup Buddy itself never runs downloads or installs.
- **No disk formatting:** Setup Buddy never formats, partitions, or wipes drives, and never flashes phones or unlocks bootloaders.
- **Localhost only:** All `/api/setup-buddy/*` routes live under `cc_ext/setup_buddy.py` and inherit the Control Center's `127.0.0.1` bind, Host-header check, and per-session `X-Victor-Token` authentication.

_Victorious · VictorLinux_
