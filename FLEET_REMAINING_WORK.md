# Victorious Framework — Fleet integration handoff

[**Night School synthetic pilot**](tools/night-school/README.md) runs from the VictorLinux checkout. GPU qualification and coordinator routing are separate milestones.

Snapshot: 2026-11-30. Scope: scheduled reviews, companion apps and coordinator shell acceptance. This is not a complete audit of every fleet repository.

## Completed (merge metadata rechecked)

- [x] [Droidcommand-AI #390](https://github.com/Victorious93/droidcommand-AI/pull/390): opt-in hourly/daily WorkManager review reminders, bounded deduplicated queue, explicit review/dismiss. Worker never executes commands or AI prompts. Head `c75f618235dab0d4012351c941fc081aa62c0ed7`; merge `829ab4a39311bb84dafdb61591520d445a88f8b1`.
- [x] [VictorSuite #127](https://github.com/Victorious93/VictorSuite/pull/127): cancellable companion APK downloads, progress, length and SHA-256 verification, cleanup, existing package/signer checks and interactive install consent. Head `53aac1d9ec24aa10cc9eae75eaa2377ff5dc7896`; merge `6d5f99987e16dd33f1019785c74b4fc087a9b48a`.
- [x] VictorSuite #126 bootstrap tooling previously reported merged; do not recreate. Actual fork bootstrap remains outstanding.

## P0 — unblock VictorLinux

- [x] [PR #70](https://github.com/Victorious93/VictorLinux/pull/70): approval-gated `victor-fleet verify-shell DEVICE_ID`. **Merged** 2026-12-01 as `09f3929` (rechecked 2026-12-03).
- [x] **Superseded 2026-12-03:** Build ISO run 46731255427 on `main` `b687a43` (includes #70) passed `build` and `boot-test`. The earlier branch failure logs were never recovered, so its cause is unknown. Original entry: ~~Recover actual failure logs from [Build ISO run](https://github.com/Victorious93/VictorLinux/actions/runs/46490226260), [retry boot-test job](https://github.com/Victorious93/VictorLinux/actions/runs/46490226260/job/142185312608). Previous monitoring reported Validate and Pi image passed, ISO compilation/upload passed, boot-test failed twice; logs returned 404 BlobNotFound and no step details. These historical CI observations were not independently refreshed for this documentation commit.~~
- [x] ~~Inspect workflow and recover logs or reproduce boot-test in a suitable runner. Preserve diagnostic output. Apply only evidence-based fixes on the existing PR branch; do not overwrite unrelated work.~~
- [x] ~~Recheck exact current head and require completed success for Validate, VictorLinux Pi image and Build ISO. Only when mergeable=true and all required checks pass, mark ready and squash-merge with expected head SHA. Verify actual merge commit. Do not bypass checks.~~
- [ ] Once all three tracked PRs are verified merged, disable only the dedicated Complete Fleet Automation PRs automation.

## P1 — owner bootstrap and release integration

- [ ] Owner executes existing bootstrap procedure for all seven actual companion forks. Consult VictorSuite #126 and repository instructions for authoritative names and commands; do not invent package IDs or fork mappings.
- [ ] Verify each fork's identity, branding, package compatibility, CI, signed APK release and corresponding trusted companion catalog metadata. Never publish private signing keys or credentials.
- [ ] Verify real downloads, cancellation, interrupted transfer cleanup, wrong digest/length rejection, package/signer rejection and interactive Android installation.

## P1 — real paired Android acceptance (requires hardware)

- [ ] Install compatible builds on a real Android device; pair with VictorLinux using documented secure pairing. Confirm live terminal and shell_oneshot readiness.
- [ ] After #70 is merged, run `victor-fleet verify-shell DEVICE_ID`; approve on phone. Require exact random-marker stdout, empty stderr and actual exit status 0.
- [ ] Test denial, offline/disconnect, timeout and revoked permissions. No command may run without required approval. Record device/build versions and sanitized results.
- [ ] Test VictorTasker hourly/daily reminders, disabled default, deduplication, deletion/cancellation, notification permission denial and Doze behavior. Timing is approximate. Verify worker does not execute shell or AI.
- [ ] Record rooted/unrooted capability differences where applicable. Do not claim hardware acceptance from CI or simulated transport.

## Completion rules

Keep requested, implemented, merged, CI-tested and hardware-verified statuses separate. For #390 required checks are CI, Android Checks, Build APK, Emulator Smoke Test; for #127 require Build. Historical monitoring reported these green before merging. Refresh GitHub evidence before new merge decisions. Update this handoff with links, exact SHAs, test results and unresolved blockers as work progresses. Preserve existing security and approval boundaries.
