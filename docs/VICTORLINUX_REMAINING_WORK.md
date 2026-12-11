# VictorLinux — remaining work and contributor handoff

**Owner:** Victorious  
**Snapshot:** 2026-11-30, P0 status refreshed 2026-12-03 against `main` `fef9f00`.  
**Verified main:** `49be55decfda7e435d5953cb40673da8bdb038af` (at start of this documentation task).  
**Scope:** VictorLinux portable and permanent OS, remote PC control, Linux compute workers, distributed AI, release and hardware acceptance. This is a prioritized backlog, not a production-readiness claim.

## Target outcome

VictorLinux must work as a standalone private AI workstation, a bootable persistent USB/external-drive OS (including supported Victorious Flash phone-as-USB), a permanent PC OS, and an explicitly authorized remote fleet node. Keep existing Arch, Debian and Raspberry Pi editions; make Debian permanent installation the first supported installed-OS path. One active VictorLinux coordinator assigns tasks to authorized Android and Linux workers. No duplicate scheduler, hidden cloud dependency, automatic remote authorization, or requirement that the user abandon Ubuntu before validation.

## Verified baseline — do not rebuild these from scratch

| Component | Evidence | State |
|---|---|---|
| Portable Arch/Debian builds and Pi desktop/headless | Existing build trees; [#68](https://github.com/Victorious93/VictorLinux/pull/68) | Built and live-boot CI passed; physical acceptance pending |
| Permanent Debian installer preview | [#64](https://github.com/Victorious93/VictorLinux/pull/64), [installer guide](../debian-edition/docs/INSTALL_PREVIEW.md) | Merged; preview builds and live-boot CI passed; **not a verified installed OS** |
| Isolated BIOS/UEFI install launcher and two-boot verifier | [#65](https://github.com/Victorious93/VictorLinux/pull/65) | Merged; tests cover harness; interactive installation still required |
| PC node CLI, optional boot reconnect, dashboard, SSH hardware inspection and RustDesk client launcher; scoped client proposal API | [#68](https://github.com/Victorious93/VictorLinux/pull/68), [PC node guide](pc-node.md) | Merged; Validate, Arch ISO, Debian ISO and Pi workflows passed; actual network/device tests pending. Includes #62, #63 and #66. |
| Linux compute worker | [#69](https://github.com/Victorious93/VictorLinux/pull/69), [worker guide](../fleet/docs/LINUX_WORKER.md) | Merged; Validate, Pi image, Build ISO successful. Real coordinator TLS/SQLite integration tests, not physical multi-PC tests. |
| Linux worker operations | `linux.hardware`, `linux.hash_text`, opt-in `linux.hash_file` | Read-only, foreground, explicit enrollment; no inference, build execution, artifact input or arbitrary shell |
| Existing fleet coordinator | [protocol and guide](../fleet/docs/FLEET.md), [client API](../fleet/docs/CLIENT_API.md) | Shared scheduler, pairing, leases, fencing, approval, job DAGs and artifact protocol; extend rather than replace |

The existing Linux worker and Android worker share the existing paired-device quota (default 4); increase/configure limits deliberately after reviewing scheduling and resource costs, not by creating a second coordinator. Mesh tags/network visibility are not proof of authenticated worker enrollment, SSH access, or executable AI capability.

## P0 — close outstanding safety and release blockers

- [x] **Done (2026-12-03 recheck):** #70 merged as `09f3929`, #71 as `418f2c5`, #74 as `3f40dfa`. Build ISO run 46731255427 on `b687a43` (contains all three) completed with `build` and `boot-test` both successful; Validate, Debian ISO and Pi image also green on `main`. Original entry kept below for history.
- [x] ~~Recheck current heads and actual workflow results for [#70](https://github.com/Victorious93/VictorLinux/pull/70) (approval-gated physical shell verifier; latest inspected Validate/Pi green, Build ISO failed), [#71](https://github.com/Victorious93/VictorLinux/pull/71) (multi-device readiness; Validate/Pi green, ISO running), and [#74](https://github.com/Victorious93/VictorLinux/pull/74) (discard queued terminal input on finalization; checks running/pending). Read #74's cross-repo compatibility note before merge: ensure Android treats final response state as authoritative despite a close sequence gap.~~
- [x] **Superseded:** the #70 branch boot-test failure did not recur on `main` (boot-test passed on `b687a43`). The original logs were never recovered (404 BlobNotFound), so the root cause of the branch failure is unknown; treat a future boot-test failure as new evidence, not as this one.
- [x] ~~Recover exact #70 failure logs and reproduce the failing step; do not infer root cause from a cancelled or failed workflow alone. Keep full diagnostics and avoid competing/cancelled ISO jobs. Do not weaken gates.~~
- [x] #72 merged as `1272a5a`, #73 as `72f009f` (see `fleet/docs/REMAINING_WORK.md` and root `FLEET_REMAINING_WORK.md`).
- [x] ~~Preserve separate cross-repository handoff PRs [#72](https://github.com/Victorious93/VictorLinux/pull/72) (shell/coordinator lifecycle) and [#73](https://github.com/Victorious93/VictorLinux/pull/73) (companion bootstrap/scheduled-review integration). Reconcile their statuses with actual merges when those documents land. This file does not replace them.~~
- [ ] Audit Linux worker journal limits, cleanup/retention, stale ACK/receipt handling, cancellation and lease fencing under failure. Never silently replay a side-effecting job. Test both coordinator and worker crash/restart, pin mismatch, revocation, duplicate identities, lost media, interrupted network and storage-full errors. Preserve existing protocol compatibility.
  - Progress 2026-12-11 (JVM-free, Python only): worker tests now also pin cancel-before-assignment (a late assignment for a cancelled attempt never runs), truthful cancel answers for pending/ready/result/done attempts, one application per repeated message id, and revocation persisting across a worker restart (no execution, no network). Still open: coordinator crash/restart, lost media, interrupted network during enrollment. Item stays unchecked.
  - Progress 2026-12-11b (Python only, real local coordinator/TLS, simulated network faults): an enrollment interrupted before it reaches the coordinator leaves no identity and the same pairing secret still works; a reply lost after the coordinator processed it leaves no half identity locally, the consumed secret is refused (no second device), and a fresh secret enrolls. The coordinator keeps one orphaned device record that the owner must revoke; there is no automatic cleanup. Still open: coordinator crash/restart mid-lease, interrupted network during multi-message exchanges, lost media.
  - Progress 2026-12-11c (Python only, real local coordinator/TLS, coordinator restarted on the same state directory): a coordinator restart while a job is leased to the worker (assignment journaled, not yet run) runs the synthetic hash job once in this test and the job succeeds; a restart after the worker recorded its result but before delivery delivers the stored result without re-execution. Same TLS identity after restart is asserted. Still open: worker crash mid-execution, interrupted network during other multi-message exchanges, lost media.
  - Progress 2026-12-11d (Python only, real local coordinator/TLS, crash simulated by an exception the worker does not catch, not a real kill -9): a worker that dies after the attempt ACK but before its result is committed leaves the attempt `ready` with no `complete`/`fail` queued; the restarted worker runs the bounded read-only operation once more and the job succeeds with one `done` attempt (the documented repeat-a-read trade-off in `linux_worker.py`; the operations are read-only, so nothing with side effects is replayed). If the lease expired while the worker was down, the restarted worker does not execute: it records a redacted failure and the job does not succeed. Disabling the lease check makes that test fail. Still open: interrupted network during other multi-message exchanges, lost media. Item stays unchecked.
  - Partial: finished-attempt retention (pruned at worker start) and `cancel_ack` for cancelled/abandoned attempts are implemented with unit tests. Test added that a storage-full error while recording a result rolls back atomically (no half-recorded result) and recovers on the next cycle (simulated with a SQLite trigger, not a real full disk). Crash/restart is covered for a recorded result. Duplicate identity is tested (a second process on the same state directory is refused by the lock, re-enrolling over an existing identity is refused before any request, and an assignment addressed to another device creates no attempt); A simulated workspace disappearance records a redacted failure without re-execution after restoration; actual removable media has not been tested.
  - Pin mismatch after enrollment is tested against a real second coordinator with a different certificate: the worker stops with a non-retryable `WorkerError` before sending the credential or the pending completion (no request is made), keeps its journal intact, and delivers the pending result without re-execution, when the genuine coordinator returns. The separate restart tests cover a journaled lease and a recorded result; network interruption during a multi-message exchange remains open.

Security audit status (see [SECURITY_AUDIT.md](SECURITY_AUDIT.md)): F-12 (#79), F-14 (#78) and F-15 (#77) merged after this snapshot; F-16 pack pinning implemented on branch `ccr-0af90892-kpivx7`. F-10, F-12 and F-14 are unit-tested but **not booted**; F-14's Arch firewall has not yet been built into an Arch ISO.

## P1 — distributed Linux and AI execution (can be developed before physical PC access)

- [ ] Add opt-in bounded local-model inference executor to the existing Linux worker. Use the existing local llama.cpp gateway/model discovery and real capability checks. Select an explicit owner-approved local model/endpoint, verify availability, context/budget/backend, bound tokens/time/output, cancel streams, and return typed results. No arbitrary URL fetching, automatic cloud fallback, shell execution or model downloads.
- [ ] Register distinct live inference operations using the existing resource-placement contract (`fleet/victorfleet/vos_resources.py`); review Android interoperability before changing names or protocol. Hardware estimates are not verified inference capacity. Enforce memory limits, avoid overcommit, preserve independent CPU/GPU/VRAM per node, and report why a job cannot run. Start with task-level parallelism, not cross-machine VRAM pooling or tensor parallelism claims.
- [ ] Build authenticated input/result artifact support for Linux workers using existing coordinator attempt-scoped artifact grants, size quotas, SHA-256 verification and private workspace staging. Reject traversal, symlinks, unauthorized or mismatched attempts, unexpected content and interrupted uploads. Add dependency/handoff tests across Linux and Android.
- [ ] Design cancellable, owner-approved development jobs for dedicated isolated workspaces with explicit toolchain and command allowlists, resource/time limits, process group cleanup, no root, network off by default and sanitized output. Do not expose a general remote code execution API; review sandbox availability on each edition.
- [ ] Distinguish Linux/Android devices and network-only peers in the Control Center. Add live worker capabilities, job status, model/queue capacity, pending approval, explicit cancellation and per-node disable/revoke. Retain existing phone controls; no secret logging or misleading readiness indicators.
- [ ] Provide opt-in worker service lifecycle (foreground remains supported), persistent owner-approved policy, reconnect only with an independently verified enrollment, backoff, health and clear stop/revoke controls. No automatic worker activation from an unfamiliar USB host; verify trusted per-machine approval rather than trusting copied state.
- [ ] Test a mixed fleet under real HTTPS with several independent worker identities, concurrent jobs, offline/online transitions, dependency failures, revoked workers, quota/capacity limits, data integrity and restart. Use fixture/mocked results only as labeled evidence. Integrate VictorBots/DroidCommand AI through scoped proposals and the existing single scheduler, not broad admin credentials.

## P1 — permanent installation, safety and recovery

- [ ] Run full interactive installation in a disposable QEMU disk in **both BIOS and UEFI** using `debian-edition/tests/install_vm.py`. Confirm target choice is interactive, the late setup succeeds, remove ISO, boot from disk, sign in as victor, verify password-gated sudo and disabled remote services.
- [ ] Run `/usr/local/lib/victorlinux/victor-installed-verify --record` in the guest; reboot and run `--verify-reboot`. Save sanitized JSON and installer logs, boot IDs, exact artifact checksum and firmware type. A successful live boot or fixture test cannot close this gate.
- [ ] Test install cancellation, wrong disk/preservation of an unrelated disposable virtual disk, encrypted-root boot/recovery and bootloader failures; audit all installed-mode storage/credential/update hooks. Validate the supported account policy; do not advertise arbitrary usernames or dual boot until tested.
- [ ] Verify standard Debian security updates, repository integrity, package upgrades, backup/restore of installed settings/models/project data and recovery after failed upgrade. Define an explicit, tested rollback strategy and recovery media; current preview is not a signed VictorLinux update/rollback system.
- [ ] Validate Xfce login, Control Center, developer tools, model paths, permissions and local AI after installed reboot; preserve the normal portable build. Document a migration from Ubuntu that requires verified backups and never overwrites a user's only copy of data.
- [ ] Update documentation to keep preview, portable and eventual supported installed release clearly separated. See [INSTALL_PREVIEW.md](../debian-edition/docs/INSTALL_PREVIEW.md).

## P2 — portable and remote PC acceptance (physical hardware required)

- [ ] Boot supported BIOS/UEFI PCs from a real USB and external SSD/HDD; test persistence, varying storage capacities, removable-drive safety, read-only/temporary modes, updates preserving data, and power-loss behavior. Test supported rooted Android Victorious Flash ISO exposure; a phone cannot boot a PC merely by plugging into an already-running host.
- [ ] Verify actual AMD RX 6800 XT Vulkan acceleration, CPU fallback, GPU detection/model recommendations, memory pressure, offline inference, suspend/resume, networking, Bluetooth/audio and developer toolchains. Record hardware, driver/backend, model hash, context, throughput and limits. Do not promise ROCm support without testing.
- [ ] On two separately provisioned authorized PCs, verify Mesh join, saved-identity reconnect, explicit kernel flag `victor.mesh-reconnect=1`, offline Wi-Fi behavior, refusal of unsafe enrollment, default-off remote services, Headscale ACL isolation, revocation and lost-drive response.
- [ ] Verify independently pinned SSH host keys, terminal, hardware inventory, separately authorized private RustDeskV relay and reconnect behavior. Replace interim stock client with a verified compatible signed/pinned fork artifact when available; never silently use a public relay. Headless hosts without a display must report unavailable instead of promising desktop access. BIOS/power-off access requires separate KVM/power hardware.
- [ ] Pair the actual 3–4 Android devices plus Linux peers subject to configured quota. Verify real shell approval/exit status, root/Shizuku permission transitions where applicable, parallel jobs, file handoff, worker recovery, per-device revocation, and combined results. Follow #70/#71/#74 and the separate Android handoff. Do not claim acceptance from emulators or fixtures.
- [ ] Test a safe permanent installation on a spare target after VM gates pass. Only promote to primary OS after successful physical acceptance and verified restore/backup procedure.

## P2 — release engineering and documentation

- [ ] Generate reproducible, separately named Arch portable, Debian portable, Debian installer and Pi artifacts with hashes, build provenance and documented dependencies. Verify release signing and update policy before distribution; distinguish CI artifacts from actual published releases.
- [ ] Document the supported boot modes, install/recovery, LAN/VPN security, node/worker pairing, scoped AI jobs, known limitations and troubleshooting in the manual. Keep the fleet's standalone applications usable without the coordinator.
- [ ] Coordinate actual app compatibility with DroidCommand-AI, VictorSuite, VictorBots, File-Manager, Victorious Mesh, RustDeskV and Victorious Flash; use authoritative repo status and existing protocols instead of inventing integrations. Keep APK signing/credentials out of Git.
- [ ] Produce a final acceptance report listing each tested OS, device, artifact SHA-256, exact commit, scenario, observed result, known failure, and manual-only steps. Publish only the capabilities supported by evidence.

## Rules for every contributor and coding agent

1. Start by reading current `main`, open PRs, relevant source/tests and the linked guides. This snapshot ages; update it rather than recreating merged code. Work on focused branches and keep the single coordinator.
2. Preserve owner consent, per-device/project scoping, private networking, strict host-key/certificate checks, default-off services, and existing features. Never mount or erase unrelated disks, store secrets in Git, or add unreviewed remote execution. Respect user data and the standalone editions.
3. Record **requested / implemented / built / tested / merged / physically verified** separately. Include PR link, head/merge SHA, relevant CI run and artifact hash. If a task is partly complete, say exactly which test is missing.
4. Before merging, inspect the exact current head and all applicable checks, resolve actual conflicts, require completed success and use expected-head-SHA merge protection. No cancelled, pending or failing required build qualifies as green. Do not label a feature complete just because a document or test fixture exists.
5. Update this checklist when a milestone changes. If no real PC or phone is available, finish the software/VM preparation and explicitly mark physical acceptance blocked. Do not replace the owner's Ubuntu installation until release gates are satisfied.

## Recommended implementation order

1. P0 CI/session safety and existing worker hardening.
2. Bounded local inference and authenticated artifact handoff.
3. Installed OS VM acceptance, backup/recovery and updates.
4. Isolated development execution, mixed-worker dashboard and integration.
5. Physical multi-device, GPU, portable and installed-OS acceptance.
6. Verified release artifacts and manuals.

This roadmap is intentionally specific to VictorLinux. It is not a complete audit of every Victorious Framework repository.
