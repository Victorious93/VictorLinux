# Victorious fleet coordinator (VictorLinux)

One active task-assignment authority for **three or four** DroidCommand phones. It runs on the VictorLinux machine, as an
**unprivileged** process, and is shared by both editions (Arch `airootfs/` and Debian `debian-edition/`) through one
implementation in `fleet/` (`fleet/install.sh DEST` copies it into each edition's image tree at build time; nothing is
duplicated and nothing is downloaded at boot). Pure Python standard library plus the `openssl` CLI, both already in both images.

Status vocabulary used below: **VERIFIED** = exercised by an automated test in this repository, run on the build host;
**UNVERIFIED** = implemented or designed but not exercised on the target (physical phones, a booted ISO, a real LAN).

## Ownership

| Concern | Owner |
|---|---|
| Who runs which job, when (queue, leases, retries, reports) | **VictorLinux coordinator (only)** |
| Whether a phone may run an operation, approvals, grants, root, audit | **DroidCommand on that phone (only)** |
| Workers' schedules | none — workers never schedule |
| Mesh VPN, RustDesk, Flash, File-Manager, VictorSuite | unchanged; the fleet works on an authorised LAN without Mesh |

## Scoped proposal clients

See [CLIENT_API.md](CLIENT_API.md) for the separate owner-issued client credential and proposal interface. This does not change the worker protocol or permit remote administration.

## Linux PC worker

The [Linux worker](LINUX_WORKER.md) joins the existing coordinator through the same protocol, with opt-in read-only operations, persistent attempt tracking and pinned TLS. The existing device quota includes both Linux and Android workers. Local `inference.run` is opt-in. Allowlisted `dev.run` jobs stay off until the owner starts the worker with `--allow-dev-jobs` and `--dev-workspace`, and each job still needs a local owner decision. There is no arbitrary remote shell.

## Run it

```sh
victor-ctl fleet start            # or: victor-fleet start   (background, current user, local-only 127.0.0.1)
victor-ctl fleet status           # persistence durability, devices, capabilities, job counts
victor-ctl fleet pair             # single-use pairing payload + coordinator fingerprint (read it out to the phone)
victor-ctl fleet config --enable-network 192.168.1.20   # explicit LAN/VPN address; wildcard binds are refused
victor-ctl fleet stop
```

Before requesting a remote shell, check its **live** readiness (no command is run):
```sh
victor-fleet doctor                     # all paired phones
victor-fleet doctor --device DEVICE_ID  # selected phone
victor-fleet verify-shell DEVICE_ID      # harmless end-to-end proof; requires phone approval
victor-fleet exec DEVICE_ID --shell 'printf hello'  # prompts for owner approval in VictorSuite
```
The `verify-shell` command checks readiness, sends only a randomly marked `printf` through the existing authenticated coordinator and **owner-approved** VictorSuite one-shot path, and demands exactly that stdout and an actual exit code of zero. It uses bounded output capture, does not request root, and returns a failure code if the phone refuses the request, the connection is lost, or output does not match. A successful run against a connected physical phone provides practical evidence of that particular setup; CI simulation alone cannot establish device support.

The doctor requires an online DroidCommand worker and both VictorSuite Terminal and One-shot permissions. A stale "ready" flag from an offline phone is never treated as ready. Exit codes: 0 ready, 3 not ready, 2 no matching paired device. The actual command still requires on-device user approval in VictorSuite. DroidCommand-AI and VictorSuite must both have the matching live AIDL broker support (see DroidCommand-AI PR #380 / VictorSuite PR #123).

Everything the Control Center's **Fleet** section (Debian: Tk tab; Arch: web tab) does is one of these commands. The Fleet tab classifies enrolled Linux compute workers, enrolled Android devices, and network-only mesh peers separately. A mesh peer is never shown as a ready worker. Live capabilities, queue slots, reported `vos_resources` AI budget (a hardware estimate, not verified inference capacity), jobs, pending approvals, job cancel, and per-node disable/revoke come from this same coordinator.
Implemented verbs: `serve start stop status logs [--file] pair devices pause resume enable disable revoke unpair config
submit plans review approve jobs cancel report workflow batch-hash|apk-test|checksum|handoff|tasker
health recommend pin unpin`.

Optional health sharing (`victorlinux_fleet_health_v1`) is off until a paired phone opts in. `victor-fleet health` shows cached sample age and freshness. `victor-fleet recommend` is read-only placement advice and never dispatches a job. Older phones that send no health fields keep working.

* Networking is **local-only until you enable it**. `--enable-network ADDR` binds that one address; `0.0.0.0` needs a
  deliberate `allow_wildcard` in `config.json`. Opening a router port is out of scope and never done.
* `config --share-plan on|off` lets phones see their plan's job list so their owner can approve a reviewed batch once (default **off**;
  see "Plan manifest").
* Plans are **reviewed before first dispatch** by default (`config --plan-approval on|off`). `review` shows, per job, which phones
  could take it *right now*, and flags jobs nobody can run.

## Persistence (one authoritative store)

SQLite (WAL, `synchronous=FULL`) in `<data root>/fleet/fleet.db`, mode 0600, plus `artifacts/`, `tls/`, `config.json`.

* Debian: `/run/victor/root` → `VICTORDATA`. Arch: `data_root` from `/run/tori/persist.json` when `mode == persistent`.
* **The live OS root does not survive reboot and is never used as durable storage.** If the data partition is missing, read-only,
  `tmpfs`/`overlay`, or the user chose a temporary session, the coordinator still runs but `status` reports
  `durable: false` with the reason and the Control Center shows a warning. `VICTOR_FLEET_DIR` overrides the path for tests and is
  durable only if `VICTOR_FLEET_DIR_DURABLE=1` is also set by the owner.
* Local chat/inference never depends on the fleet service: it is off by default and not started at boot.

## Protocol (versioned: `protocol_major` 1)

Transport: HTTPS, TLS ≥ 1.2, coordinator self-signed EC P-256 certificate. Phones **pin the coordinator public key** (SPKI SHA-256,
the same pin DroidCommand's `CertificatePinner` already uses); the owner confirms the full-certificate fingerprint shown on the
coordinator against the phone during pairing. TLS verification is never disabled.

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /v1/enroll` | single-use pairing secret + device-key signature | create the device credential |
| `POST /v1/exchange` | device bearer credential | send ≤64 envelopes, ack inbound, long-poll ≤25 s for outbound |
| `PUT /v1/artifacts/<job>/<attempt>/<name>?sha256=` | device credential, current attempt only | upload (size/SHA-256 verified, quotas) |
| `GET /v1/artifacts/<id>` | device credential, producer **or** active assignment listing it as an input | download |
| `POST /v1/rotate` | device credential | rotate the credential (old one dies at once) |

Envelope: `{protocol:{major,minor}, msg_id, type, sender, target, sent_at, payload, in_reply_to?}`. Message types — worker→coordinator:
`enroll_request hello heartbeat ack progress complete fail cancel_ack approval_needed artifact_offer node_message`; coordinator→worker:
`enroll_response assignment cancel revoke node_message`. Payload schemas are fixed by the golden fixtures in `fleet/fixtures/v1/` (valid
and invalid, with expected error codes). The DroidCommand worker repo carries byte-identical copies guarded by `MANIFEST.sha256`; both
sides run the same fixtures. Rules: unknown optional fields are ignored; unknown types and other majors are rejected with a structured
error `{code, message}`; payloads are bounded (256 KiB/message, 64 KiB job args, 64 jobs/plan, 16 KiB node-message body).
This is **not** the local Android Messenger envelope reused as a network protocol; it is its own authenticated, versioned contract.

Capabilities are **live** and typed per operation: `available` (an executor really works), `granted` (permission/consent held now),
`owner_interaction_required`; root is separate (`available/granted/grant_expires_ms`); device state carries battery, charging,
thermal, free storage, foreground-busy. A configured flag or installed package is not an executable capability.
Inference location, model tool support, prompt-cache support, phone-worker operations and desktop-session availability are separate
capabilities and never share a flag.

### Plan manifest (optional, **off by default**)

An `assignment` may carry one extra object, `plan`, listing every phone job in the plan it belongs to:
`{plan_id, jobs:[{job_id, op, args, requires_root?}]}` (2–25 jobs, whole manifest ≤ 96 KiB). It exists for one purpose: a phone's owner can
review the plan once and approve a batch, instead of tapping once per job. **The coordinator never needs it and a phone never needs it to
run a job.**

* Off unless the owner runs `config --share-plan on` (`share_plan_with_phones` in `config.json`; shown by `status`). Read on every
  assignment, so switching it takes effect on the next assignment sent.
* Sent only when the plan has between 2 and 25 phone jobs; coordinator-local jobs (`coordinator.*`) are never listed; a manifest over the
  size cap is dropped and the job is assigned exactly as before. Each job's `args` are the same args its own assignment will carry, because
  a phone binds its owner's approval to exactly what it was shown.
* The manifest is **information, not authority**. It cannot assign a job, widen a permission or approve anything. A phone ignores a
  manifest it cannot validate (fixtures `plan_ignored/*` pin which ones) and still runs the assignment; whether to offer a batch at all, and
  which jobs it can ever cover, is decided on the phone and can be switched off there independently.
* Fixtures: `assignment_with_plan.json` (valid) and `plan_ignored/` (valid assignments with unusable plans), byte-identical in the DroidCommand
  repo like every other fixture.

### Identity and pairing

1. `victor-fleet pair` creates a secret that is single-use and expires (default 10 min), stored only as a hash.
2. The phone generates (Android Keystore on the real app) its own EC P-256 key and signs
   `victorfleet-enroll-v1 \n <coordinator cert fingerprint> \n sha256(secret) \n nonce`; the coordinator verifies proof-of-possession and
   binding to *its own* identity (a man-in-the-middle's cert makes the signature invalid).
3. The coordinator issues a random 256-bit **per-device** credential (stored as a hash). There is no fleet-wide secret.
4. `revoke`/`unpair` kill the credential immediately; `/v1/rotate` rotates it. Inference credentials are unrelated to this one.

## Scheduling and recovery semantics

* Plans are DAGs; submission rejects cycles, unknown dependencies, unknown fields, >64 jobs, over-large args.
* A job is dispatched only when the plan is approved, dependencies **succeeded**, and a phone is eligible *by its latest live capability
  report*: online, enabled, not paused, operation available **and** granted, root (valid > 60 s ahead) if required, thermal not
  severe+, battery above floor (15 %) or charging, free storage, below its concurrency limit, and — for `ui_exclusive` jobs — no other
  foreground UI job on that phone. Pinned jobs never move to another phone. Least-loaded eligible phone wins.
* **Leases and fencing:** each dispatch creates attempt *n* with a lease refreshed by that phone's heartbeats/progress. Results are
  accepted only for the *current* attempt from the *same* phone; anything else is rejected `stale_attempt` and the old worker is told to stop.
  The fence is monotonic across retained attempts; a never-started assignment that is lost gets its retry back by raising the job's own retry limit, and its number is never reused.
* **No exactly-once claim.** Delivery is at-least-once with persisted de-duplication by `(sender, msg_id)`.
* Lost phone: *assigned but never acked* → requeued, retry not consumed (nothing ran). *Running* and `idempotent` with attempts left →
  requeued. *Running* and not idempotent → **`needs_review`**, never replayed automatically. Revocation behaves the same.
* Cancellation: queued → `cancelled`; running → `cancelling` until the phone confirms `stopped`; lease lapse → `cancelled_unconfirmed`.
  A job is never reported cancelled while it may still be running.
* A job waiting on the phone owner is `awaiting_approval` (never success) until the phone reports progress after the decision.
* Deadlines expire queued jobs and cancel running ones. Dependents of a non-successful job become `dep_failed`.
* Coordinator restart: all of the above is in SQLite; un-acked outbound messages are redelivered.

## Node messages and artifact hand-off

Coordinator-relayed only: phone A → coordinator → phone B as `node_message` (≤16 KiB, topic + JSON body, data only). A message cannot
cause execution or widen B's permissions; only an `assignment` from the coordinator can. Artifacts move phone → coordinator →
phone: a phone may download an artifact only if it produced it or holds an active assignment listing it as an input. Integrity is checked on
upload (SHA-256 + size) and again by the receiving phone. There are no direct phone-to-phone transfers.

## Built-in workflows

* `workflow batch-hash --root DIR [--shards N] [--device ID]…` — partitions owner-provided files (size-balanced), phones hash their shard
  with no root, the coordinator merges and **verifies every file appears exactly once with the expected size** → `combined-manifest.json`.
* `workflow apk-test --root DIR --apk REL --package PKG --device ID` — step list is built from the phone's *live* operations
  (`apk.install`, `apk.launch`, `apk.a11y_walkthrough`, `apk.instrumentation`, `apk.diagnostics`); refused if the phone cannot install.
  Verdict: **FAIL** if any step failed, **PASS only if a behavioural check (accessibility walkthrough or instrumentation) ran and passed**,
  else **INCONCLUSIVE** (installed/launched only). Evidence artifacts are kept.
* `workflow handoff --op-a X --op-b Y` — job B consumes job A's `output` artifact through the coordinator.
* `workflow tasker --device ID --workflow-id ID [--deadline-s N]` — asks one paired phone to run one VictorTasker workflow its
  owner offered (DroidCommand-AI operation `victortasker_workflow`). The plan is one job pinned to that phone, submitted
  **unapproved**, with arguments `{"workflow_id": "<id>"}` only (1-128 letters, digits or `-`). The coordinator refuses any other
  arguments, and a plan for this operation that names no phone, from any submitter. The phone still checks that the workflow is offered
  and valid, asks its owner before the run, and asks again for every step; the job shows `awaiting_approval` meanwhile. It is
  assigned only while the phone reports the operation available (the owner turned requests on and offered a workflow). Not idempotent,
  one attempt: a decline fails it, and a phone that goes silent mid-run parks it in `needs_review` instead of re-sending it.
  Heartbeats keep the lease alive, so a workflow longer than `lease_s` is fine while the phone stays connected.
  Contract: [DroidCommand-AI VICTORTASKER.md](https://github.com/Victorious93/droidcommand-AI/blob/main/docs/VICTORTASKER.md#victorlinux-workflow-requests-optional-off-by-default).
  Simulated phones only (`fleet/tests/test_victortasker_route.py`); not run against a real phone.

`owner_interaction_required` normally holds a job back until the owner has acted. Operations whose contract is to ask the owner
during the job (currently only `victortasker_workflow`) are assigned anyway; the phone reports `approval_needed` while it waits.

## What is and is not verified

VERIFIED (automated, build host): enrollment (single-use/expiry/binding/pinning/limits/rotation), auth and revocation, schema and
fixture validation, capability-aware assignment incl. root/battery/thermal/storage/UI-exclusivity/pinning, cycle detection,
leases + fencing + stale results, lost-phone semantics, reconnect reconciliation, restart recovery, de-duplication, cancellation states,
approvals, artifact integrity/quotas/traversal, three-phone batch-hash with real SHA-256, APK verdict rules, node-message relay,
persistence-durability reporting, Arch web Control Center tab driven in headless Chromium, the optional plan manifest (default off, switch
effective on the next assignment, job cap, size cap, coordinator-local jobs excluded, validator and golden fixtures).
Workers in these tests are **simulated** (a Python worker and the real Kotlin `core-fleet-worker` over real HTTPS) — they prove the
coordinator and protocol, not Android.

UNVERIFIED: any physical phone; Android Keystore identity; foreground-service/WorkManager lifecycle; real LAN/VPN; root grants;
battery/thermal readings on hardware; the Debian Tk tab rendering (syntax-checked only); a booted ISO containing the coordinator.
Model-assisted planning is **not implemented**: submission is deterministic/manual and validated; nothing needs a model or tool calling.

## Protocol 1.1: phone terminals, one-shot commands and message drafts

Additive minor (`protocol.minor` 1). 1.0 peers keep working: an older phone simply does not report the new operations, and the
coordinator shows each feature as `not_supported` with the action "update DroidCommand on the phone". The 1.0 fixtures are unchanged
byte for byte; 1.1 adds `terminal_open|terminal_status|terminal_close|draft_deliver|draft_status` fixtures (valid and invalid).

**Independent availability.** Every paired phone reports, per operation, `{available, granted, status?, detail?, min_version?}` with
`status` one of `ready permission_needed owner_interaction_required version_outdated not_installed untrusted revoked unavailable`.
Operations: `terminal.session`, `shell.oneshot`, `terminal.root` (privileged, separate), `message.draft.sms`, `message.draft.email`.
`victor-fleet devices` / the Control Center show *terminal* and *messaging* separately, each with offline / permission / version /
not-installed / untrusted states and an actionable next step.

**Terminal (`victor-fleet terminal DEVICE`, Control Center → Open terminal).** The coordinator only sets up and relays; the shell is
owned by VictorSuite on the phone after its owner approves.
1. Desktop (local admin socket, mode 0600) asks for a session. The coordinator sends one ephemeral `terminal_open`
   `{session_id, desktop, mode, privilege, cols, rows, nonce, expires_ms, binding}` where `binding = sha256(session, device, desktop,
   privilege, mode, command, nonce)`.
2. The phone shows the owner the peer, target, privilege (and command for a one-shot) and must echo `binding` in `terminal_status:open`.
   A mismatch ends the session (`failed`). The phone must announce `open` before it produces any process output.
3. Live bytes use `POST /v1/terminal/<sid>/exchange` (device credential, session must belong to that device) on the phone side and the
   admin socket on the desktop side: sequenced chunks `data|resize|signal|eof|exit|close`, de-duplicated by `seq` (the relay answers the phone with `ack` = highest phone chunk it consumed; the phone resends anything above it and, while the session is not yet `open`, the relay consumes nothing), 16 KiB per chunk,
   1 MiB backpressure bound. The relay forwards only the fields a chunk kind defines and drops any others. Ctrl-C is byte 0x03 for the remote pty; `signal INT` is also accepted.
4. States: `requested → awaiting_approval → open → closed`, or `denied failed revoked expired disconnected`.
   Revocation (`revoke`/`unpair`) ends a live session immediately. A phone that stops polling for 12 s ends the session
   (`disconnected`): **input typed meanwhile is dropped, never queued or replayed, and a session never moves to another phone.**
5. Not durable by design: `terminal_open/close` and `draft_deliver` use an in-memory, TTL-bound, hand-over-once queue, never the
   outbox, jobs or retry tables. Terminal contents are held in memory only and are not written to the database, events or logs.

**One-shot (`victor-fleet exec DEVICE -- cmd args…`).** Same path with `mode=oneshot`: owner approval names the target and the exact
command; output is streamed back (`stdout|stderr` channels) with the real exit status. Takes no live input. It is not a job and is
never retried. Privileged (`--privileged`) needs the phone's separate `terminal.root` grant and its own approval.

**Message drafts (`victor-fleet message draft-sms|draft-email DEVICE …`).** The coordinator hands a draft to VictorSMS; it never sends
and holds no mail credentials. States `pending → received → declined | submitted | failed`, or `unknown` (never acknowledged / no
outcome in time). A retry re-offers the *same* draft id and hash; the phone de-duplicates by id, so a retry can only re-show a draft.
Bodies, subjects, recipients and attachments are never stored or logged. The coordinator's retry cache drops them when an outcome is known or when the original review window ends (24 hours by default, measured from draft creation), whichever is first. A retry does not extend the review window. A buffered offer is not handed to a polling phone after that deadline, and the coordinator discards expired offers on its regular tick even if the phone never polls. Revoking a phone pairing discards that phone’s cached draft bodies and pending offers without altering prior receipt metadata or another phone’s drafts. The saved status may remain unknown if the phone never reports an outcome.
The database keeps only id, device, channel, recipient count, hash, state and coordinator-authored diagnostic text.
The internal content digest binds the offer to its phone receipt. Desktop draft status does not expose that digest.
The coordinator discards phone-supplied status text and does not return it from older records. A failed draft has a generic
status; check VictorSMS on the phone for details. This does not migrate or erase historical database rows.

Before preparing any draft, run `victor-fleet message doctor --device DEVICE_ID`. Add
`--channel sms` or `--channel email` to check just that grant. It reports whether the paired
DroidCommand-AI worker currently exposes the VictorSMS draft handoff, plus counts by review state
from the last 50 drafts fleet-wide. It never creates, retries, or sends a draft. Exit **0** means
all selected channels are ready for handoff, **2** means no matching device, and **3** means
at least one channel is not ready. **Ready** does not prove carrier delivery, and **submitted**
is not proof of delivery. VictorBots remains an Android-side participant; this coordinator
check does not exercise bot behavior or verify actual Android app installation.

VERIFIED (this repo, `fleet/tests/test_terminal_messaging.py`, simulated phone with a real pty/subprocess): relay in/out/resize/Ctrl-C/exit,
denial, binding mismatch, input-before-approval dropped, revocation mid-session, disconnect without replay, duplicate-chunk de-dup,
non-redelivery, expiry, contents absent from DB and events, one-shot output/exit status from the *selected* host, drafts
received/declined/submitted-once/failed/unknown, retry cannot double-submit, validation of header injection and credentials, restart
→ unknown, 1.1 fixtures, CLI `exec`/`message`/`devices`. UNVERIFIED: any real phone, VictorSuite, VictorSMS, Android.

## Protocol 1.3: signed remote wipe of a lost phone's Island

Additive minor (`protocol.minor` 3); older phones don't report `island.wipe.remote`, and `victor-fleet devices` shows
`remote_wipe` as `not_supported`. By default only VictorLaunch's Island work profile can be wiped this way. Scope `phone`
(24 Dec 2026, Victorious's "Start it") factory-resets a **rooted** phone whose owner turned the whole-phone wipe on in DroidCommand
(VictorLaunch `phone.wipe`, off by default); the phone erases Island instead if root fails there. `remote_wipe_phone` shows its
readiness.

```sh
victor-fleet wipe island DEVICE_ID --confirm DEVICE_ID [--days 7]   # retype the device id; 1 to 30 days to pick it up
victor-fleet wipe phone DEVICE_ID --confirm DEVICE_ID --erase-everything [--days 7]   # whole phone; can't be undone
victor-fleet wipe list | status WIPE_ID | cancel WIPE_ID
```

* **Who can ask:** the owner, through the local admin socket only. The scoped client API and the agent gateway have no route to it.
* **Signed:** `wipe_request {wipe_id, scope:"island"|"phone", issued_ms, expires_ms, coordinator_key, signature}`. The signature is
  SHA256withECDSA by the coordinator's own TLS key over `"victorfleet-wipe-v1\n" + [wipe_id, device_id, scope, issued_ms, expires_ms]`
  (compact ASCII JSON), so it is bound to one phone. `coordinator_key` is the DER SPKI; the phone checks its SHA-256 against the
  SPKI pin it stored at pairing, then the signature, its own device id and the expiry.
* **Durable on purpose:** unlike terminal, draft and microphone messages, a wipe goes through the durable outbox, because a lost
  phone may be offline for days and the request holds no secret. It is redelivered until the phone acknowledges it; the phone
  de-duplicates by `wipe_id`. A coordinator restart keeps it.
* **On the phone:** DroidCommand AI passes it to VictorLaunch's `island.wipe`. VictorLaunch erases Island only if its owner turned
  the remote wipe on there, which needs Allow on the phone. DroidCommand reports `wipe_status`: `received`, then `wiping`,
  `done`, `refused` (with the reason, for example the switch is off or the key isn't the pinned one) or `failed`.
* **Limits:** one open wipe per phone; at most 3 per phone in 24 hours; it expires unpicked after the chosen lifetime and is then no
  longer sent. It can be cancelled only before the phone picks it up. If the phone was handed it and then reports `wiping`,
  `done`, `refused` or `failed` after the coordinator marked it `expired` (the report arrived late, or the clocks differ), the
  phone's report replaces `expired`, so an erased Island is never recorded as a wipe that did not happen.
* **Stored:** id, device, scope, state, detail, times, and the signed request in the outbox. Events log `wipe_requested`,
  `wipe_<state>`, `wipe_<state>_after_expiry` and `wipe_cancelled`.

VERIFIED (`fleet/tests/test_remote_wipe.py`, simulated phone over real HTTPS, real openssl signatures): delivery and a single erase,
the signature checks against the pinned SPKI and fails for another device id, refusal when the phone's switch is off or the key isn't
pinned, retyped device id, only island or phone, a whole-phone wipe needing `erase_everything` and the phone's own switch, a
phone-scope signature that doesn't verify as an Island one, one open wipe and the daily limit, cancel before pickup, no cancel once handed over, an
offline phone picking it up after a coordinator restart, expiry, a status from another phone rejected, final states kept, the
`remote_wipe` readiness, and the 1.3 fixtures (the fixtures' signatures are real: each throwaway key's private half was discarded).
UNVERIFIED: DroidCommand's side, VictorLaunch's erase on a real phone, any real phone at all.

