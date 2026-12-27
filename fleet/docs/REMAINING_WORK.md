# VictorLinux fleet coordinator — remaining work

**Snapshot:** 2026-11-30; coordinator simulation evidence updated 2026-12-09. Cross-repository master tracker: [DroidCommand-AI FLEET_REMAINING_WORK.md](https://github.com/Victorious93/droidcommand-AI/blob/main/docs/FLEET_REMAINING_WORK.md).

## Merged functionality

- [x] Owner-controlled, authenticated coordinator: pairing, capability-aware jobs, plan review, queues, leases, artifacts and reporting. Consult [FLEET.md](FLEET.md) for exact scope, fixtures and limitations.
- [x] `victor-fleet doctor [--device DEVICE_ID]` checks live Terminal/One-shot readiness without executing a command ([VictorLinux PR #61](https://github.com/Victorious93/VictorLinux/pull/61)).
- [x] DroidCommand-AI routes live terminal messages to the scoped VictorSuite AIDL broker ([DroidCommand-AI PR #380](https://github.com/Victorious93/droidcommand-AI/pull/380)); VictorSuite reports per-caller trust/scopes ([VictorSuite PR #123](https://github.com/Victorious93/VictorSuite/pull/123)).
- [x] Phone-side read-only VictorSuite connection diagnostics exist in DroidCommand ([#387](https://github.com/Victorious93/droidcommand-AI/pull/387)).

**Merged is not physical-device verified.** Simulation tests cannot prove that Binder permissions, Android approvals, a particular LAN, USB boot, persistence or an actual phone shell behave correctly.

## Coordinator simulation evidence (2026-12-09)

[Main Validate](https://github.com/Victorious93/VictorLinux/actions/runs/48425583975) ran all three four-phone cases on `126cf4f65f97738b947b7a27b77848ba5e78c0b2`. These are synthetic peers exercising the coordinator over loopback TLS, not Android runtimes.

| Verified in CI | Scope |
|---|---|
| [Approval, cancellation and reconnect](https://github.com/Victorious93/VictorLinux/pull/89) | Four simulated phones keep tasks and receipts separate; an old attempt is fenced on reconnect. |
| [One revoked worker is isolated](https://github.com/Victorious93/VictorLinux/pull/90) | Revoked work has no accepted result; independently approved work on the other workers can finish. |
| [Revocation persists across restart](https://github.com/Victorious93/VictorLinux/pull/91) | The revoked pairing stays refused after restarting on the same state; the other three pairings reconnect, and one completes a new approved synthetic hash task. |

None of the physical rows below are closed by these results. The [separate three-app no-send checklist](https://github.com/Victorious93/VictorBots/blob/main/docs/FLEET_NO_SEND_SMOKE.md) also remains unverified on a device.

## P0: real device end-to-end acceptance (VERIFY)

The step-by-step script to run on a real PC and phones is [docs/FLEET_ACCEPTANCE.md](../../docs/FLEET_ACCEPTANCE.md). Tick the items below only after that hardware run (or mark them BLOCKED with a reason).


- [ ] Record specific VictorLinux build/commit, PC hardware, Android model/API version, DroidCommand/ VictorSuite signed APK versions and trust fingerprints.
- [ ] Boot the selected VictorLinux edition on the actual PC (live-only USB and installed-OS modes where applicable); verify coordinator startup, persistence/durability reporting and network bind settings.
- [ ] Pair and fingerprint-confirm at least one Android worker; verify `victor-fleet doctor` reports both required shell scopes ready.
- [ ] Send `victor-fleet exec DEVICE_ID --shell 'printf hello'`, approve on the phone in VictorSuite and capture exact output and exit code. Repeat with nonzero exit and with denial.
- [ ] Verify disabled worker, missing signing certificate/scope, revoked trust, wrong TLS pin, offline device, timeout, interrupted session, unpair and cancellation fail closed (no silent replay/success).
- [ ] Test 3–4 phone coordination, parallel jobs, reconnect and persisted recovery using the real target network and artifact transfers.
- [ ] Attach sanitized PASS/FAIL/BLOCKED matrix and logs to a GitHub issue; no tokens, passwords or private device data.

## P1: usability and orchestration

- [ ] Validate Control Center's fleet UI on the actual Arch/Debian editions, including phone readiness, running sessions, error/retry state, approval, cancel and output/exit status.
- [ ] Add any missing UI affordances only after the above hardware test identifies the gap; keep CLI as the authoritative debug path.
- [ ] Test USB boot on intended flash/phone-as-USB target and SSD/HDD persistence. A green ISO workflow is not proof of a bootable device on target PCs.
- [x] Add an explicitly reviewed, schema-validated route for VictorTasker workflows. `victor-fleet workflow tasker` (see [FLEET.md](FLEET.md#built-in-workflows)); simulated phones only. VictorLinux owns fleet scheduling; Android's WorkManager provides local **review reminders**, not unattended shell execution.
- [ ] Run one VictorTasker request against a real phone: offered workflow, the owner's approval on the phone, a decline, the route turned off, and a workflow longer than the lease while the phone keeps sending heartbeats.
- [x] Signed remote wipe of a lost phone's Island work profile, protocol 1.3 (`victor-fleet wipe island`, see [FLEET.md](FLEET.md#protocol-13-signed-remote-wipe-of-a-lost-phones-island)); simulated phones only. DroidCommand's signature check and its hand-off to VictorLaunch are a separate DroidCommand-AI PR. 2026-12-25: the two whole-phone wipe tests from #210 were defined outside the test class and never ran; they now run (14 tests in `test_remote_wipe.py`), and a phone report that arrives after the coordinator expired the wipe is recorded instead of dropped (simulated phone; no real phone).
- [ ] Run one remote wipe against a real phone with a throwaway Island: switch off (refused), switch on (erased), phone offline until after the coordinator restarts, cancel before pickup.
- [ ] Keep optional mesh/VPN, RustDeskV, phone control, microphones and AI execution separately permissioned. Never silently widen shell/root permissions through discovery or retries.

## Dependencies and merge rules

- Phone: [DroidCommand-AI tracker](https://github.com/Victorious93/droidcommand-AI/blob/main/docs/FLEET_REMAINING_WORK.md).
- Shell/add-ons: [VictorSuite tracker](https://github.com/Victorious93/VictorSuite/blob/main/docs/FLEET_REMAINING_WORK.md).
- For every new PR, classify it as PROPOSED / IMPLEMENTED / BUILT / CI-TESTED / HARDWARE-VERIFIED / RELEASED. Require passing current-head CI and explicit real-device evidence for hardware claims.

**Not done:** a complete approved Android shell command captured from a real VictorLinux PC and a physical phone. This cannot be verified from GitHub CI alone.

## Victorious Continuity

Planned under the [shared fleet roadmap](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md#victorious-continuity). Phase numbers follow the fleet plan.

**Phase 1 (Linux side), implemented in software, not physically verified.** Per-peer, per-direction, per-capability, expiring Continuity grants are enforced at the coordinator, default-deny, with sharing off by default and no privilege inheritance. Revoking one peer cancels its outstanding Continuity requests and leaves other peers' grants intact. See `fleet/victorfleet/continuity.py` and `fleet/tests/test_continuity_phase1.py`. Real phones, a physical PC boot and Victorious Mesh are not verified. The Arch Control Center Continuity tab (sharing switch, directional grant form, grant and peer revoke, redacted decision log) is implemented in software and checked by `tests/test_control_center_continuity.py` and `tests/browser_ui.js` with simulated phones; it is not physically verified on real hardware.

**Phases 1 and 5.** Follow the [VictorLinux backlog](../../docs/FLEET_REMAINING_WORK.md#victorious-continuity). Test independent worker grants with one offline phone and one lost completion response. Reconcile the job ID before reassignment and verify that no second job starts. Record simulated and physical results separately.

## Mobile AI comparisons · 26 December 2026

The [VictorRoute checklist](../../docs/FLEET_REMAINING_WORK.md#mobile-ai--victorroute-and-worker-comparisons) covers the proposed worker comparisons. The current preview ranks owner-supplied evidence. It does not dispatch prompts or activate a worker. Paired hardware results remain open.
