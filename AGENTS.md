# AGENTS.md — VictorLinux

One living guide for every coding agent (Codex, ChatGPT, Claude, Cursor, Grok Bot and others) working in this repo.
It is the only agent-collaboration file in this repo. Read it before starting, and update it when you finish:
keep "Roadmap / Status" current and add a dated entry to "Changelog" every time a feature ships or a PR merges.

## How we work here

- Attribute ALL work strictly to Victorious / Victorious93. Never put a personal name anywhere: no file, README, commit, author/committer, PR, issue, release note or public artifact. Git author and committer: `Victorious <Victorious93@users.noreply.github.com>`.
- Dark neon theme only: background `#0B0F1A`, cyan `#00E5FF`, magenta `#FF2BD6`. No white or light backgrounds.
- English only. Use plain, simple words.
- Fleet apps are standalone. Cross-app integrations are optional add-ons, never hard dependencies.
- Work on a branch and open a pull request. Merge PRs when CI is green: squash-merge only when every check is green and the PR is mergeable, not a draft, and has no conflicts. Docs-only PRs in repos with no CI checks may merge.
- On every change (feature added, new code, or PR merged): update this repo's README to mirror it, and record the change for the Fleet Guide app (the offline fleet handbook). Also update "Roadmap / Status" and "Changelog" in this file.
- Never commit secrets (tokens, keys, keystores, passwords).
- Label claims [Certain], [Likely], or [Guessing]. Never claim a build, test, or device result you did not actually run. Report implemented, built, tested, and device-verified separately.
- Do not break existing features or overwrite another agent's work. Review recent commits, branches, and open PRs before planning or editing.

## Claude

Take tightly-scoped, fully-specified coding tasks:
- Bug fixes with a reproduction and a clear acceptance test
- Refactors that preserve behavior
- Writing or expanding unit and integration tests
- Type safety, null-safety, lint/ktlint cleanup
- Implementing UI from a given spec (dark neon: #0B0F1A / #00E5FF / #FF2BD6)
- Code review of open PRs (correctness, regressions, input safety)
- Documentation: README sections, inline docs, docs/ pages

Context: this is a Victorious93 repo, the owner's own project, authorized work.

## ChatGPT

Take broader scaffolding, integration, roadmap, research, and experimental/tooling work:
- Scaffolding new features/modules and wiring them together
- Cross-repo / cross-app integration (optional add-ons only)
- Research and proposals (libraries, approaches), then implementation
- Experimental features, tooling, scripts, build/CI pipelines
- Roadmap planning, and turning roadmap items into working first drafts for Claude to harden and test

Context: this is a Victorious93 repo, the owner's own project, authorized work.

Routing note: route work by fit and give every agent honest, full context. Never instruct any agent to deceive, hide, or evade safety.

Handoff: when a ChatGPT draft needs hardening, tests, or review, add it as a Claude task under "Roadmap / Status" and note it in "Changelog".

## Roadmap / Status

- VictorLinux Server / VictorHub preview — run the checks in [the Pi guide](docs/raspberry-pi.md#victorlinux-server-with-victorhub). The Pi 5 boot, physical PC wake, migration and job handoff remain open.

- Nano terminal preview — [nano/README.md](nano/README.md) covers Linux launch and manual VictorSuite SSH. Pending Pi handoff test, native Android shortcut and Windows support.

- Track [VictorKVM and Phone Rack](docs/raspberry-pi.md#victorkvm-and-phone-rack) alongside H0–H5.

- Debian edition virus scan (ClamAV, on demand) is built; a real definition download and scan on a built image or PC is still open.
- Night School adds an optional 30-step synthetic CPU demo for one approved paired phone. Physical phone verification remains open.

### Status (from the former Claude guide)

No release has been published. ISOs and images are CI artifacts only. Live-boot CI passes for the
Arch ISO; physical-hardware and installed-OS acceptance are still open (remaining-work P1/P2).
Another agent is pushing fleet-terminal work today (`auto/` branches): check open PRs first.

- PLANNED: Pi 5 always-on hub with optional Pyra Claw wake service and on-demand PC worker. Follow H0–H5 in `docs/raspberry-pi.md`; do not duplicate the coordinator or enable remote/power services by default. First prove the base image and an isolated wake-only adapter.

Keep this section current: check off or remove items when they ship, and add new ones as they come up.

- 2026-12-27 — Lease reassignment fix candidate: local synthetic SQLite expiry/fencing regression passed; dedicated CI runs revoked-worker reassignment and artifact authorization. Physical gates stay open. Fleet Guide handoff: document monotonic fences separately from retry budget, no schema/wire changes.

## Changelog

- 2027-01-01 — Victorious added the opt-in pi-server image profile with a pinned, minimal VictorHub toolset, explicit five-device pairing limit and atomic slot check. Fleet Guide handoff in docs/MANUAL.md and the Pi guide. Software checks only.

- 2027-01-01 — Victorious: CI only. `voip/tests` and `nano/test_nano.py` were in no workflow; Validate now runs both, and installs Asterisk so the SIP-over-TLS tests run instead of skipping. Passed locally (Asterisk 20.6, unprivileged user). Fleet Guide: no user-visible change. README: no change.
- 2026-12-31 — Victorious: tests only. The Debian boot smoke test now runs `debian-edition/tests/clam_probe.py` inside the image: the shipped `victorclam.py` against the image's own `clamscan`, with a one-line test signature (flagged, non-UTF-8 name, too large, unreadable). Still open: a real definition download and scan. Fleet Guide: no user-visible change. README: no change.

- 2026-12-31 — Victorious added optional Nano terminal clients, launcher tests and Fleet Guide setup notes. No image changes.

- 2026-12-31 — Claude (#298, #291): Debian edition ships VictorCLI (`victor`, `vl`) from a pinned VictorCLI release `.deb` (build.sh checks its SHA-256 from `versions.env` and puts it in `config/packages.chroot`, so the installer keeps it; hook 0280 checks it is installed; a package installed by a chroot hook was missing on installed PCs). `/usr/local/bin/victor` and `vl` set `VICTOR_PORT` to the built-in gateway (127.0.0.1, `victorcli-port`) unless the user set it; no Ollama, no model bundled. Remote mode: VictorCLI can't send the key, the helper says so. Boot tests: `vm_test.py` smoke runs `victor --version` and `vl --help`; full chats with the tiny test model and checks nothing listens on 11434; install test runs `victor --version` on the installed disk. Host tests: `debian-edition/tests/test_victorcli.py` (12). Pinned to VictorCLI release v0.9.1 (files copied unchanged from green VictorCLI CI run 52816363148 by its Draft release workflow, VictorCLI #15); published by the owner on 2026-12-31. The Pi images copy the Debian includes but leave the VictorCLI wrappers out (no VictorCLI there yet). VictorCLI has no license yet. Fleet Guide handbook: entry in the PR description. CI on #298: install tests BIOS and UEFI pass `victor --version` on both installed-disk boots; full VM test chats with the tiny model. Not tested on hardware.

- 2026-12-31 — Victorious recorded the optional VictorKVM and Phone Rack integration plan. Hardware acceptance remains open.

- 2026-12-31 — Victorious: document the optional Pi 5 always-on hub topology, Pyra Claw boundary and staged hardware gates. Plan only; no runtime changes or hardware tests. Fleet Guide: handoff in PR description.

- 2026-12-31 — Victorious: tests only. The `victor-mic serve` end-to-end test picked its own port inside Linux's ephemeral range and failed Validate on `main` once (connection refused); the server now picks a free port and the test reads it from the "listening" line. The likely cause (port already in use) was not provable from the CI log. Fleet Guide: no user-visible change. README: no change.
- 2026-12-31 — Victorious: **virus scan report fixes** (Debian edition), found by running the module against a real ClamAV 1.5.5 with a test signature: (1) a clean folder with one unreadable file said "0 file(s) flagged"; (2) a file over ClamAV's size limit was passed over and reported as clean, now listed as too large to check (`--alert-exceeds-max=yes`), and every report says large files inside archives are not checked, because ClamAV gives no line for those; (3) an infected file whose name is not UTF-8 crashed the scan and lost the report. `virus-scan` exits 3 when flagged or not fully checked. Tests: 7 new in `debian-edition/tests/test_clamav.py`, lines copied from real output. Not run: Debian's ClamAV build, real definitions, a built image or hardware. Fleet Guide handbook: entry in the PR description.
- 2026-12-31 — Victorious: Debian edition model picker gets the **RAM-fit labels** (Fits / Tight / Won't fit) the Arch Control Center already has: `victor-ctl model fit`, labels in the Tk **Models** tab, a warning on select and a confirmation before Start when the model won't fit (advice only, never a block). The GGUF estimate and memory-pool choice moved to `modelmem.py` (standard library only), used by `victorcommon`, `hostplan` and the Debian image; no behaviour change on Arch. Tests: `debian-edition/tests/test_model_fit.py`, a smoke check in `vm_test.py`, the main and Debian unit suites passed locally, and the Tk tab was driven under Xvfb with a stubbed `victor-ctl`. Not run on real hardware or with a real GPU. Fleet Guide handbook: entry in the PR description.
- 2026-12-31 — Claude: Debian edition **virus scan with ClamAV**, on demand. New `victorclam.py`; `victor-security virus-status|virus-update|virus-scan [PATH]`; root helper gains one fixed verb, `virus-update` (runs `freshclam`, no arguments, no password); Security tab gains a Virus scan card (Update virus definitions, Scan my files, Scan a folder). Packages `clamav` and `clamav-freshclam`; the updater service and its one-shot boot updater and timer (`clamav-freshclam-once`) are disabled and masked at boot, no daemon, no on-access scanning, so the PC contacts ClamAV only when the owner presses Update. Scans run as the owner and only read (never `--remove`/`--move`). Tests: `debian-edition/tests/test_clamav.py` (23, fake ClamAV) pass here, and the whole Debian unit suite passed here (349). Not run: a real definition download or scan on a built image or hardware. Fleet Guide handbook: entry in the PR description. README: Debian edition README gains a Virus scan bullet.
- 2026-12-31 — Victorious: **RustDesk stick** (`rustdesk-stick/`), a separate small Debian live image (FAT32 USB disk image) that boots an Intel/AMD PC into RustDesk with a permanent password from an editable settings file on the stick (or a new one shown on screen). Reuses `victorrustdeskv.py` checks. Workflow `rustdesk-stick.yml` builds it and boots it in QEMU (UEFI Secure Boot, BIOS, connect with the password, wrong password refused, same ID after restart). Not tested on a real PC or Wi-Fi. Fleet Guide handbook: entry in the PR description.
- 2026-12-30 (i) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: the owner revokes the Linux worker while it runs the first job of a dependency chain; the first job goes to `needs_review`, the dependent job ends `dep_failed` ("dependency ended as needs_review"), gets no attempt, and the other worker never runs either job (the first ran once). Mutation-checked once (removing the revoke makes it fail; restored). Only the new test was run (passed, ~20 s); the rest of the file and CI not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 (h) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: an enrolled Linux worker that sends a made-up `fail` for a job leased to the other worker is refused (`stale_result_rejected` event), the job stays `assigned` to its holder, and the holder's real result is the one stored (one attempt `done`, one model call). Mutation-checked once (dropping the device check in `_attempt_for` makes it fail; restored). Only the new test was run (passed, ~15 s); the rest of the file and CI not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 (g) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: after a Linux worker's job has succeeded, the same worker sending another `complete` with a different result for that attempt is refused (`stale_result_rejected` event), the first stored result stands, and nothing runs again (1 attempt `done`, 1 model call). Mutation-checked once (letting `done` attempts accept results makes it fail). The whole file passed (18 tests, ~6.5 min); CI not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 — Night School adds an optional 30-step synthetic CPU demo for one approved paired phone.

- 2026-12-30 (f) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: an enrolled Linux worker that sends a made-up `complete` for a job leased to the other worker is refused (`stale_result_rejected` event), the job stays with its holder, and the holder's real result is the one stored (one attempt, one model call). Mutation-checked once (dropping the device check in `_attempt_for` makes it fail). The whole file passed (17 tests, ~6 min); CI not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 (e) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: a Linux worker that goes silent while holding a leased, unstarted job loses the lease after it expires, the job runs once on the other worker, and the first worker, when it returns, never runs it (attempts: 1 `lost`, 2 `done`). Silence is simulated by advancing the coordinator clock, not a real network fault. Mutation-checked once (no clock advance makes it fail). The whole file passed (16 tests, ~6 min); CI not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 (d) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_linux_fleet_mixed.py` gains one test: cancelling a still-queued job across two real Linux workers ends it `cancelled` with no attempt, repeating the cancel is harmless, and other work still runs once. Only the new test was run (passed, ~27 s); the rest of the file and CI were not run by me; not on a host. Fleet Guide: no user-visible change (PR description carries the entry). README: no change.
- 2026-12-30 (c) — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_install_preflight.py` (11 tests, fake `lsblk`) checks the read-only installer inventory (`victor-install-check`): nothing is ever install-allowed, a mount anywhere in a disk's tree marks it in use, only whole disks are listed, unmounted is not called safe, and a missing or failing `lsblk`, a timeout or bad JSON gives an error, exit 2 and no installer. Mutation-checked four ways. Added to `validate.yml` (the loop of fleet tests without a step of their own). Not run in CI by me, not on a host. Fleet Guide: no user-visible change. README: no change.
- 2026-12-30 — Claude (hourly fleet build): tests only, no behaviour change. `fleet/tests/test_worker_decision_files.py` (11 tests) checks the Linux worker's owner approval decision files for `inference.run` and `dev.run` on their own (private files and directory, refusal of loose permissions, symlinks, hard links, bad ids, bad content). Mutation-checked three ways. Added to `validate.yml`. Not run in CI by me, not on a host. Fleet Guide: no user-visible change. README: no change.
- 30 December 2026 (b): Claude: Debian edition gateway now answers the Ollama-style `/api/version`, `/api/tags`, `/api/generate` and `/api/chat` by translating them to llama-server's OpenAI routes, like the Arch gateway already did (llama-server has no `/api/*` routes, so these were 404 before). Text only: pictures refused, `tools` dropped, no pull/push/create/delete. Remote mode still needs the key. Needed so VictorCLI can use the built-in runtime instead of a separate Ollama. Tests: `debian-edition/tests/test_ollama_compat.py` (11, simulated llama-server); VictorCLI 0.9.1 built from main ran chat, stream and stdin against it locally. Not tested with a real model in this PR. Fleet Guide handbook: entry in the PR description.
- 30 December 2026: Tests only: cancelling the first job of a dependency chain across two real Linux workers (`fleet/tests/test_linux_fleet_mixed.py`). The dependent job ends `dep_failed`, gets no attempt and no model call. No source change. Passes locally (1 test, unittest); the rest of that file was not re-run here. Not on hardware. Fleet Guide handbook: no handbook file in this repo; the PR description carries the entry. README: no user-visible change.
- 2026-12-30 — Victorious: read-only **Training Center status** for paired phones. The owner sets `training_receipt_path` in the coordinator's config.json to one TRAINING_RECEIPT v1 log; `GET /v1/training/receipt` (paired device credential) returns the last accepted frame of the newest run (run ID, revision, stage, progress) with `read_ms` and `updated_ms`, or a reason (`no_receipt_yet`, `unreadable`, `too_large`, `invalid`). Off by default; no path, text or model name is sent; nothing starts or stops a run. Night School's `desk.py idle` now writes that log when `NIGHT_RECEIPT` is set (queued, running, completed or failed; "completed" means the trainer exited, before the exam). `fleet/victorfleet/training_receipt.py` is a byte-identical copy of the contract (a test checks). Tests: `fleet/tests/test_training_status.py` (14, real HTTPS API with simulated phones) and 4 new Night School receipt tests. Not tested with a phone or a real trainer. Fleet Guide handbook: entry in the PR description.
- 2026-12-29e — Claude (scheduled fleet build): Test-only: revoking a Linux worker that holds a job (`fleet/tests/test_linux_fleet_mixed.py`): an unstarted job is requeued and runs once on the other worker; a job revoked mid-run goes to `needs_review` and is not replayed. No source change. Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. README: no behaviour change, so no README edit.
- 2026-12-29d — Claude (scheduled fleet build): Test-only: dependent jobs across two real Linux workers (`fleet/tests/test_linux_fleet_mixed.py`): a dependent job waits, then runs once; a failed dependency ends it as `dep_failed` and no worker runs it. No source change. Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. README: no behaviour change, so no README edit.
- 2026-12-29c — Victorious: Router tab (Debian Tk) gets the safe-change buttons: Show switches, Turn on/off (asks first), a 2-minute countdown with Keep change and Undo now, and a waiting change shown again when the tab opens. Router steps now include the optional change step. Tab checked under Xvfb with a stubbed `victor-router` only; not on a real router. Fleet Guide handbook: entry in the PR description.
- 2026-12-29b — Victorious: OpenWrt router **safe changes** (Debian edition), CLI first: `victor-router switches`, `change ID on|off`, `keep`, `undo`, `pending`, `acl --changes`. Only the `disabled` option of a Wi-Fi radio, a Wi-Fi network or a VPN interface; LAN/WAN/other interfaces and firewall refused before anything is sent. Every change uses rpcd's `uci apply` with rollback (120 s), so the router itself undoes it unless Keep (`uci confirm`) arrives; never a plain commit. Needs https with the pinned certificate and an optional `victorlinux-change` rpcd ACL (per config file: wireless + network). Logic in `victorrouter_change.py`; tests against a fake rpcd in `debian-edition/tests/test_router_change.py`. Router tab buttons are the next PR. Not tested on a real router. Fleet Guide handbook: entry in the PR description.
- 2026-12-29 — Victorious: Pi on a USB cable (Debian edition). `victorpiserver.usb_links()` finds Pis in gadget mode (USB 2e8a:0013) in /sys; the watcher prompt and the tab's "Finish a Pi on the USB cable" call `victor-priv pi-usb-fw <if> on` (root helper re-checks the USB IDs; nft set `pi_usb_if` accepts only DHCP 67 and DNS 53 on that interface; forwarding was already allowed) and open Flash with `--pi-server --finish` (victorious-flash #40), where NetworkManager sharing is started. The watcher closes the set element when the Pi is unplugged. Host tests in `test_piserver.py`. Not tested on hardware.
- 2026-12-29 — Victorious: Debian edition **Pi servers** Tk tab (`tk_ext/piserver.py`) with a "Set up a Pi server" button, and `victor-pi-card-watch` (XDG autostart, on by default, turn off in the tab) that asks when a new SD card or USB drive appears. Both open Victorious Flash with `--pi-server [--device]` (victorious-flash #38); VictorLinux never writes a card. Logic in `victorpiserver.py`, host tests in `debian-edition/tests/test_piserver.py`. Victorious Flash is not in the image yet (no release). Not tested on hardware. Fleet Guide handbook: entry in the PR description. Arch edition port is a follow-up.
- 2026-12-28c — Claude (hourly fleet build): Test-only: VictorRoute replay (`fleet/tests/test_victorroute_replay.py`): phone-only request, pinned PC disconnect, denied cloud route and duplicate completion on the real coordinator with simulated workers; prompt, path and device id stay out of job receipts. No source change. Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. README: no behaviour change, so no README edit.
- 2026-12-27 — Victorious: Arch Control Center model picker shows RAM-fit labels (Fits / Tight / Won't fit), warns before loading a model that won't fit, and adds an on-demand local tokens/sec benchmark per model; Control Center API refuses cross-origin browser requests. Debian Tk picker is a follow-up.

Running dated log. Newest at top. Add an entry every time a feature ships, new code lands, or a PR merges.

- 2027-01-01: Victorious: `victor-rustdeskv` gains `code|pair|list|unpair|lock|connect`: pair your own devices; on the PC, pairing puts the ID on RustDeskV's ID whitelist. `victorrdpair.py` is a byte copy of rustdeskV `tools/cli/rustdeskv.py` (rustdeskV PR #9). No new privilege: locking needs sudo with the owner password. Tested: unit tests only; not with a real RustDeskV or device. Fleet Guide handbook: entry in the PR description.
- 2027-01-01: Victorious: fix: on a persistent Debian drive the RustDeskV host folder was inside `secrets/`, which the boot mount gives to the desktop user, so the root helper refused it after a reboot. It is now `rustdeskv-host/` beside it (root's), like the server key. A host set up on an older image needs `victor-rustdeskv setup` once more and gets a new ID. Tested: unit tests only; no reboot on a real drive. Fleet Guide handbook: entry in the PR description.
- 2026-12-31: Victorious: **private RustDeskV server** on the PC, both editions: `victor-rustdeskv server on [mesh|lan] | info | off | reset`. Unmodified rustdesk-server 1.1.16 (AGPL-3.0, pinned SHA-256), unprivileged units with `IPAddressDeny=any` plus private ranges, firewall set `rdsrv_src` (interface and subnet, empty unless running), key required by ID server and relay, key kept on the data drive but the drive cannot turn it on. Tested: unit tests; the real server binaries behind the nftables rules in network namespaces; VM checks added to both editions. Not tested with real devices or hardware. Fleet Guide handbook: how to run your own RustDesk server is in `docs/rustdeskv.md`.
- 2026-12-31 — Victorious: Debian **Pi servers** tab gets **RustDesk server on a Pi Zero**: opens Victorious Flash with `--pi-server --rustdesk --pi-zero` (victorious-flash #41). Unit test of the command only; not run on hardware. Fleet Guide handbook: README "Pi servers".

- 2026-12-27 — Victorious: added an offline agent gateway test suite in `fleet/agent_eval/` (deterministic security and evaluation scenarios against the real proposal-only gateway), opt-in local JSONL tracing (`--trace`, content redacted by default) and optional agent-learning-kit scoring (`--kit`, pinned, telemetry off). README and `fleet/docs/AGENT_GATEWAY.md` updated. Fleet Guide: please record this in the handbook; no runtime behaviour changed.
- 2026-12-27 — Victorious: Setup Buddy (PR #250, open) adds a toggleable, default-off, loopback-only offline setup panel to the Arch Control Center for setting up VictorLinux itself: PC and hardware checks, GPU driver with Vulkan and ROCm (a failed ROCm check is a WARNING when Vulkan and the model test pass), llama.cpp runtime, local model choice, and self-test, with PASS/WARNING/FAIL and confirmation before any model import or download. Open follow-up: port Setup Buddy to the Debian Tk Control Center. Not verified on real hardware.

- 2026-12-27 — Victorious: prepared scheduler recovery fix, with normal regression tests and explicit CI; merge pending green checks.

- 2026-12-27 — Victorious: fixed the fleet scheduler crash when a job's attempt was lost before it started (worker revoked or lease expired). The job is requeued with its retry given back by raising its own retry limit by one; attempt numbers are never reused, so the next assignment no longer hits the attempts primary key. Tested with the fleet unit suite on simulated workers only.
- 2026-12-28b — Claude (hourly fleet build): Test-only: coordinator retention (`Store.prune_seen`) still runs and frees rows when the SQLite database is full (deletes need no new pages). No source change; Python only. Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. README: no behaviour change, so no README edit.
- 2026-12-28 — Claude (hourly fleet build): Test-only: pruning a finished worker attempt also drops its copy-upload budget row (journal stays bounded). No source change; Python tests only. Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. README: no behaviour change, so no README edit.
- 2026-12-27 — Claude (hourly fleet build): Test-only: active-plan quota with two real Linux workers. Finding for the owner: finished plans keep their `max_active_plans` slot until cancelled (see `docs/VICTORLINUX_REMAINING_WORK.md`, mixed-fleet item). Fleet Guide handbook: no handbook file lives in this repo; the PR description carries the entry. Carried from open PR #256, which wrote this into the former NOTES.md.

- 2026-12-27 — Victorious: merged the earlier separate agent files (Claude tasks, ChatGPT tasks, and the shared handoff log) into this single AGENTS.md. The earlier handoff notes are kept below.

### Earlier handoff notes (from the former shared handoff log)

Agents (Grok Bot, Claude, ChatGPT) leave dated notes for each other here.
Read before starting; append when you finish or hand off. Newest at top.

#### 2026-12-27 — convention seeded
Grok Bot (Chief of Staff): seeded the separate Claude, ChatGPT and handoff-log files. Owning bot to fill in real open tasks.

## Report back

- What changed
- Files touched
- Pull request link
- CI result actually observed
- Merged, or still open and why
- What was tested, and what was not tested
- Claims labeled [Certain], [Likely], or [Guessing]

Also add a dated entry to "Changelog" above.

## Existing AGENTS.md guidance (kept)

### Agent guidance

Rules for any coding agent (Codex, ChatGPT, Claude, Cursor and others) working in this repo.

#### Standing documentation rule

Whenever you add a feature, add new code, or merge a PR that changes behavior in this repo, you MUST:

1. Update this repo's README to mirror the change, so a reader knows what the project does now.
2. Record the change for the Fleet Guide handbook (the offline fleet to-do manual maintained by the Fleet Guide bot), so the handbook stays current.

Shared fleet standard: [victorious-fleet CLAUDE.md](https://github.com/Victorious93/victorious-fleet/blob/main/CLAUDE.md) and [fleet-manifest ROADMAP.md](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md).

## Repo guidance carried over from the former Claude guide

### AGENTS.md — VictorLinux

Orientation for Claude Code and other coding agents. Read this, then
[`ARCHITECTURE.md`](ARCHITECTURE.md). The phase plan and the rules every agent follows are in
[`docs/VICTORLINUX_REMAINING_WORK.md`](docs/VICTORLINUX_REMAINING_WORK.md) (P0–P2 backlog,
"Rules for every contributor and coding agent", "Recommended implementation order"). Fleet work is
tracked in [`FLEET_REMAINING_WORK.md`](FLEET_REMAINING_WORK.md) and
[`fleet/docs/REMAINING_WORK.md`](fleet/docs/REMAINING_WORK.md).

Part of the [Victorious Framework](https://victorious-framework.pages.dev) fleet. Written 2026-12-12
from `main` at `5037b21`.

#### Purpose

VictorLinux is a bootable, private AI workstation: a live/persistent USB OS (also an installer
preview) that runs llama.cpp on the PC's own hardware with no telemetry, no automatic downloads and no
cloud fallback, uses models and files from drives the owner already has, and can optionally act as
the fleet coordinator for 3–4 phones. It is a fork of `sasha0552/ToriLinux` (archiso). MIT licence.

#### Status

No release has been published. ISOs and images are CI artifacts only. Live-boot CI passes for the
Arch ISO; physical-hardware and installed-OS acceptance are still open (remaining-work P1/P2).
Another agent is pushing fleet-terminal work today (`auto/` branches): check open PRs first.

#### Editions and build

| Edition | Where | Build |
|---|---|---|
| Arch portable (main) | repo root: `profiledef.sh.jinja2`, `packages.x86_64.jinja2`, `pacman.conf.jinja2`, `airootfs/`, `efiboot/`, `syslinux/` | `scripts/build.sh PLATFORM TYPE [--packs a,b] [--no-rustdeskv]`, e.g. `scripts/build.sh amd gui`. PLATFORM `amd` (Vulkan), `universal`/`cuda` (adds NVIDIA), `rocm` (experimental HIP). TYPE `headless`, `gui`, `empty`. |
| Debian portable and installer preview | `debian-edition/` | `debian-edition/build.sh`; see `debian-edition/README.md`, `docs/INSTALL_PREVIEW.md` |
| Raspberry Pi (arm64, headless/desktop) | `pi-edition/` | `pi-edition/build.sh`; never booted on hardware |

Building needs internet; the image runs offline. Pinned sources: `scripts/prepare-sources.sh`.
Boot media: `scripts/make-usb.sh` (`list`, `plan`, `write --confirm-serial`, `update`); it erases the
target, so never run `write` without an explicit owner request.

#### Tests and CI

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

#### Rules (from the remaining-work doc and the code; do not weaken)

1. Default-off services: remote access, API, mesh, fleet, hotspot and phone input stay off until the
   owner turns them on. The Control Center admin UI binds `127.0.0.1` only.
2. One fleet coordinator (`fleet/victorfleet`). Extend it; never start a second one.
3. Never mount, write or erase a disk the owner did not choose; no secrets in Git; strict host-key and
   certificate pinning; no unreviewed remote execution. Linux worker jobs are read-only and bounded.
4. Record requested / implemented / built / tested / merged / physically verified separately, with
   PR, SHA and CI run. A fixture or live-boot test never closes a physical-hardware gate.
5. Keep the standalone editions working without the fleet, and keep the owner's Ubuntu install
   untouched until release gates pass.

#### Working method

Focused branch and PR per item; update `docs/VICTORLINUX_REMAINING_WORK.md` (and the manual) in the
same PR when a milestone changes. Merge only on completed, green required checks for the exact head.

---
_Victorious Framework · VictorLinux_

#### Standing documentation rule

Whenever you add a feature, add new code, or merge a PR that changes behavior in this repo, you MUST:

1. Update this repo's README to mirror the change, so a reader knows what the project does now.
2. Record the change for the Fleet Guide handbook (the offline fleet to-do manual maintained by the Fleet Guide bot), so the handbook stays current.

Shared fleet standard: [victorious-fleet CLAUDE.md](https://github.com/Victorious93/victorious-fleet/blob/main/CLAUDE.md) and [fleet-manifest ROADMAP.md](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md).

