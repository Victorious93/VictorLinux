# Victorious Framework — fleet remaining work

Owner: Victorious. Scope: VictorLinux coordinator, DroidCommand-AI workers, VictorSuite shell broker, and optional RustDeskV/Victorious Mesh transports. This is a handoff backlog, not a claim of release readiness.

**Status refresh:** 2026-12-21 against `main` `73fd95f` (merge of [PR #189](https://github.com/Victorious93/VictorLinux/pull/189)). Merged software below is unit/CI-tested unless a QEMU ISO boot is named. No physical PC, phone, or Raspberry Pi boot is claimed. `v0.1.0` remains an unpublished draft with 0 git tags.

## Verified baseline

- [x] DroidCommand-AI [#380](https://github.com/Victorious93/droidcommand-AI/pull/380): shell integration merged; Android Checks, CI, Build APK and Emulator Smoke Test passed.
- [x] VictorSuite [#123](https://github.com/Victorious93/VictorSuite/pull/123) and VictorLinux [#61](https://github.com/Victorious93/VictorLinux/pull/61): integration/readiness changes merged.
- [x] DroidCommand-AI [#386](https://github.com/Victorious93/droidcommand-AI/pull/386): Binder lifecycle hardening merged; all four workflows passed.
- [x] VictorSuite [#128](https://github.com/Victorious93/VictorSuite/pull/128): explicit process termination and late approval expiry checks merged after successful Build.
- [x] VictorLinux [#71](https://github.com/Victorious93/VictorLinux/pull/71): four-worker synthetic readiness tests. Merged as `418f2c5` (rechecked 2026-12-03); Validate and Pi image green, Build ISO green on later `main` `b687a43`.

## Model Link (phone uses the PC's models), 2026-12-15

Merged on `main` as [PR #142](https://github.com/Victorious93/VictorLinux/pull/142) (`462879d`, 2026-12-15). Reuses the optional OpenAI-compatible gateway and *Pair phone*; no new protocol, no relay. See [model-link.md](model-link.md). Simulated-phone tests only; not physically verified.

- [x] Merged (Arch edition): per-device link policy on gateway keys (model allowlist, scope private or mesh, pause), existing per-key rate limit and revocation, transport rule (pinned HTTPS, Mesh address or loopback; plain LAN HTTP and public addresses refused), inference-only paths, `GET /victor/link`, **Linked devices** Control Center tab, client contract v1.
- [x] Fixed on the way: an early gateway refusal (401, 403) left the request body unread, so a kept-alive connection parsed it as the next request. Small bodies are now drained before the reply.
- [x] Fleet `inference.run` policy on `devices.model_link_json`, set by `victor-fleet model-link` and the same Unix admin socket. NULL means the #133 behaviour is unchanged. A corrupt value fails closed. Pause blocks `inference.run` only.
- [x] Optional `fleet_device` on a gateway key so Fleet **Revoke** / **Unpair** for that one device also deletes that key. The fleet device bearer is not accepted on the gateway.
- [x] Tested in this tree, not on hardware: `fleet/tests/test_model_link.py` (pinned TLS to the gateway, fake llama-server) and `fleet/tests/test_fleet_model_link.py` (pinned TLS to the coordinator). Both are in the Validate workflow step "Model Link simulated phones".
- [ ] Phone side: implement the contract in DroidCommand-AI, VictorSuite and Victorious Browser (pin `gfp`, `/victor/link`, error codes). Not started; separate repos. Do not patch those repos from VictorLinux.
- [ ] One allowlist. The gateway lists `.gguf` file names. The fleet policy lists job aliases such as `victor-local`. They are separate stores in this slice.
- [ ] Attribute a PC-executed `inference.run` to the phone that asked. That needs a requester id on the existing job. Do not add a third protocol, and do not accept the fleet device bearer on the gateway (that credential also authorises shell jobs).
- [ ] Optional default-deny for fleet `inference.run`. NULL stays permissive so existing workers keep working. Linux worker `--require-inference-approval` ([PR #189](https://github.com/Victorious93/VictorLinux/pull/189)) is a local owner gate on that worker; it is not this fleet-wide default-deny.
- [ ] Debian edition: pairing and gateway Model Link are still absent. Debian now has a thin inference gateway that serves authenticated `GET /node` (`victorlinux_node_v1`, [PR #185](https://github.com/Victorious93/VictorLinux/pull/185)); that gateway does not implement Pair phone, named keys, or Model Link. `victor-fleet model-link` still applies where the coordinator is installed. The Pi and Debian Tk apps have no Linked devices tab.
- [ ] Mesh-only bind helper: one button that binds the gateway to the Mesh address (`tailscale ip`) and turns on HTTPS. Today the owner types the address.
- [ ] Per-device concurrency and token budgets (today only requests per minute).
- [ ] Owner-approved remote model switching for phones (today phones get `model_not_loaded`).
- [ ] Browser: `tests/browser_ui.js` opens every tab, including Linked devices, and checks the palette and page errors. It does not click Edit, Pause, or Revoke on that tab.
- [ ] Real acceptance: a real phone app over a real Headscale/Victorious Mesh to a booted VictorLinux PC with a real llama-server. Nothing was run on hardware.

## Fleet health summaries and workload placement, 2026-12-21

Merged on `main`: coordinator/CLI/tests in [PR #187](https://github.com/Victorious93/VictorLinux/pull/187) (`f6c8a03`); Control Center display and pin controls in [PR #188](https://github.com/Victorious93/VictorLinux/pull/188) (`f71c98b`). Optional `victorlinux_fleet_health_v1` stays off until a paired phone opts in. `victor-fleet recommend` never dispatches. Validate runs `fleet/tests/test_health_placement.py`. Simulated phones and Control Center unit tests only. Not physically verified.

- [x] Merged: opt-in health summaries, freshness/revocation, read-only placement advice, owner pin/unpin, Arch web and Debian Tk Fleet views.
- [ ] Real phones sending health summaries, and placement advice checked against those phones. Not started on hardware.

## Linux worker inference controls, 2026-12-21

Merged on `main` as [PR #189](https://github.com/Victorious93/VictorLinux/pull/189) (`73fd95f`). `--ai-budget-mb` / `--ai-budget-cap-mib` cap the reported AI budget. `--require-inference-approval` waits for a local owner decision before `inference.run`. Unit tests in `fleet/tests/test_linux_worker.py` and `test_linux_worker_resources.py`. Not run against a physical PC or a real llama-server in this merge.

## P0 — security and session lifecycle (no physical PC needed)

- [x] VictorLinux: fix pending input surviving terminal finalization in `fleet/victorfleet/terminal.py`. **Merged** as [#74](https://github.com/Victorious93/VictorLinux/pull/74) (`3f40dfa`) with regression tests across final states. Android-side handling of the close sequence gap still needs the cross-repo check noted in #74. Source inspection indicates `TerminalHub._finish` appends a close chunk without purging queued input. Reproduce first; preserve sequence/ack semantics and ensure the worker receives termination even when queued sequence numbers are discarded. Preserve legitimate output and exit status; do not replay input on reconnect.
- [ ] Test timeout, revocation, explicit close, disconnect, buffer overflow and late status/approval. Reject expired approvals even if a periodic tick has not run.
  - Progress 2026-12-12 (Python only, real local coordinator, simulated phone, injected clock): late approvals and late phone exchanges are now judged against the deadlines when they arrive. Before, `on_status` and `phone_exchange` relied on the 1-second tick, so in that window a late approval opened the session and a silent phone could revive it and receive queued input (`fleet/tests/test_terminal_expiry.py`). Timeout, revocation, close, disconnect and binding cases already had tests in `test_terminal_messaging.py`. Still open: the buffer-overflow limits have no test. Item stays unchecked.
  - Progress 2026-12-12b (same setup): the 1 MiB per-direction limit now has tests in both directions, and for acknowledged chunks freeing their budget (`fleet/tests/test_terminal_buffers.py`). Found and fixed: the relay kept undeclared fields on a chunk and counted only `data`, so a paired phone could hold far more than the limit in coordinator memory and have it relayed to the desktop. Only the fields each chunk kind defines are now kept. The limit counts base64 characters plus 32 per chunk, not exact process memory. Nothing was run against a real phone. Item stays unchecked.
  - Progress 2026-12-12c (Python only, in-process relay, simulated phone, injected clock): found and fixed lost output at the end of a session. A relay response holds at most 64 chunks and the desktop client read only one more batch after the session ended, so a command that finished between polls after sending 200 small chunks showed 128 of them, with its exit status still reported. The client now reads until the relay returns nothing (`desktop.drain`). Also fixed: the 120 s a final session stays readable was counted from the last activity, so an idle-closed session was forgotten on the next tick; it now counts from the end of the session (`fleet/tests/test_terminal_drain.py`). A client stalled for more than 120 s while draining can still lose the rest. Nothing was run against a real phone. Item stays unchecked.
- [ ] DroidCommand-AI: add targeted stale Binder callback, timeout, interrupted bind, null binding and shutdown regression tests. Review unpair/stop ordering and close active sessions before releasing bindings.
- [ ] VictorSuite: verify revocation during process startup, root grant removal, certificate/scope changes, signal/resize authorization, callback death and process cleanup. Review bounded retention of completed sessions. Add focused tests for any confirmed defects.

## P1 — coordinator and transport integration (no physical PC needed)

- [x] Exercise four concurrent simulated authenticated workers with independent terminal sessions, distinct tokens and bindings; test cross-device and cross-token denial, capacity, and per-device disconnect/revocation.
  - Done 2026-12-12 (Python only, real local coordinator, four simulated phones): `fleet/tests/test_terminal_multi.py` covers distinct sessions, tokens and bindings, output staying with its phone, cross-device and cross-token refusal, the four-phone pairing limit, the live-session limit (lowered for the test), and revocation or close of one session leaving the others working. No defect found. Nothing was run against a real phone.
- [ ] Simulate transport interruption, reconnect, duplicate/out-of-order chunks, stale acknowledgments, backpressure, coordinator restart and fresh approval. Never restore or replay a previous live shell automatically.
  - Progress 2026-12-12d (Python only, real local coordinator, simulated paused phone): `fleet/tests/test_terminal_replay.py` covers resent phone output, a phone sequence gap, stale acknowledgments, and a coordinator restart with a live session (old session unusable, no terminal message queued, old approval does not open a new one). Desktop duplicate/gap, offline input and buffer limits already had tests. No defect found. Still open: interruption and reconnect over the real HTTPS transport. Nothing was run against a real phone. Item stays unchecked.
- [ ] Verify durable job queues, capability-based assignment, dependencies, cancellation, file/result handoffs and recovery; distinguish durable jobs from ephemeral shell data.
- [ ] Cross-repository protocol fixtures and CI checks: envelope/version, binding hashes, state transitions, chunk sequence, capability names, permissions, errors and compatibility. Review RustDeskV and Victorious Mesh optional paths without bypassing existing trust gates.
- [ ] Validate Android APK builds, emulator tests, VictorLinux ISO/Pi builds, dependency/security checks and owner-facing diagnostics. Update setup, pairing, troubleshooting and recovery docs.

## P2 — physical acceptance (requires hardware)

- [ ] Boot VictorLinux live USB and installed OS; validate persistence and coordinator startup.
- [ ] Install current signed Android APKs on rooted and unrooted devices; pair three or four phones.
- [ ] Verify interactive shell, one-shot commands, exit status, root/Shizuku permission paths, consent, revocation, network loss, restart, and simultaneous sessions.
- [ ] Verify optional RustDeskV/Mesh connectivity and real hardware compatibility. Record device/OS versions, artifact hashes and observed results.

## VictorRoute and desktop assistance (2026-12-24, planned)

Source of ideas — [OpenUltron review](https://github.com/codeWithNitish01/OpenUltron/tree/81de965a08a1bfbfb7838745d6d1d7ab04ad233a). Keep the existing coordinator and paired Model Link.

- [ ] P1. Extend the metadata-only VictorRoute preview in `fleet/victorfleet/victorroute.py`. Retain eligibility, the 90% pass floor, task quality, p95 latency and load ordering. Show sample age, availability, first-token latency and rejection reasons. Check task complexity, memory budget including VRAM, thermal state and battery before ranking. Respect privacy policy and model pins. Never race real prompts across providers.
- [ ] P1. Compare recommendations against current placement on fixed tasks. Simulate stale scores, a fast failing worker, missing memory data, overheating and a disconnected pinned model. Report quality, latency and failure rates. Keep activation separate and owner-controlled.
- [ ] P2. Pair a phone voice session with one PC over the authenticated channel. Show the listening device, target and a visible desktop pointer before actions. Require local consent for control and fresh approval for sensitive actions. Offer mute, takeover and stop on both ends.
- [ ] P2. Test a changed window, simultaneous input, microphone revocation and a lost link mid-action. Release held inputs, silence capture and drop queued work. Require a new session before resuming. Check desktop support per session type and fall back to view-only when control is unavailable.

Training evidence belongs in the [Night School plan](../fleet/experiments/NIGHT_SCHOOL.md).

## Contribution and completion rules

1. Check current main, open PRs and existing tests before implementing; avoid duplicate work.
2. Use focused branches/PRs; preserve existing functionality, certificate checks, pairing, owner approval, per-device permissions and audit privacy.
3. Reproduce defects, add regression tests, inspect actual CI failures and fix them. Merge only when current-head required workflows are completed successfully and the PR is mergeable; use expected head SHA.
4. Update this checklist with PR links, commit SHAs, test evidence and remaining blockers. Distinguish implemented, built, tested, merged and physically verified. Do not mark physical tests complete based on mocks or emulators.
5. Do not log shell contents, credentials or pairing secrets. Do not weaken security gates to make tests pass.

This backlog covers fleet shell/coordinator readiness, not every unrelated Victorious Framework repository or feature.

## Victorious Continuity

Planned under the [shared fleet roadmap](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md#victorious-continuity). Phase numbers follow the fleet plan.

- [ ] **Phases 1–3.** Manage concurrent phone sessions independently. Show directional grants and accept explicitly selected files, tabs and document revisions. Offer development workspace handoff by project and revision with confirmation before opening. Exclude credentials and shell history.
- [ ] **Phase 4.** Use RustDeskV for display and input. Report mirrored and extended desktop support separately.
- [ ] **Phase 5.** Extend the VictorRoute preview with measured worker availability, model fit and privacy exclusions. Require approval before transferring conversation context or a Training Center checkpoint. Reconcile receipts by job ID before retry.
- [ ] **Phase 6.** Start a paired local web dashboard read-only. Show transport, last contact and missing grants. Require separate authorization for actions and close sessions on revocation.

Test three simultaneous phones, a dropped acknowledgment and a revoked browser. Confirm one job receipt, isolation of other sessions and normal standalone boot.
