# Fleet real-hardware acceptance script

A step-by-step script for Victorious to run on his own PC and phones. CI and simulation cannot close this list. Tick each row in the [PASS / FAIL / BLOCKED matrix](#pass-fail-blocked-matrix), then file the results as a GitHub issue using the [template](#github-issue-template) at the end.

This is a hardware acceptance script, not a claim that any of it has already passed on real hardware.

- **[Certain]**: taken from current code or docs on `main`.
- **[Likely]**: follows from that code, but has not been tried on real hardware.
- **[Guessing]**: plausible, not confirmed in this repository (mostly phone-app screen titles and exact error wording).

Authoritative references: [fleet/docs/FLEET.md](../fleet/docs/FLEET.md), [fleet/docs/REMAINING_WORK.md](../fleet/docs/REMAINING_WORK.md), [BOOT_CHECKLIST.md](BOOT_CHECKLIST.md), [MANUAL.md](MANUAL.md), [usb.md](usb.md). The CLI is the debug path. The Control Center Fleet screens call the same `victor-fleet` commands; they do not add a second authority.

On the **Arch** edition use `victor-fleet …`. On **Debian** and the Pi you can use that, or `victor-ctl fleet …` (it runs `victor-fleet` with the same verbs). Commands below are written as `victor-fleet`.

## 0. Record the environment

Fill this in before you pair anything. Use the image you actually boot, not a later build.

### Image and commit

1. Before writing the stick, check the image checksum and keep the file next to the ISO or Pi image:

   ```sh
   sha256sum -c out/EXACT-victorlinux-image.iso.sha256
   ```

   Record the SHA256 from that `.sha256` file. If you still have the build's `manifest-*.json`, also record its `git.commit` and `iso_sha256`. **[Certain]** in the Arch build script; Debian/Pi manifests are produced the same way.

2. After boot, copy the on-image identity. **[Certain]** in the [boot checklist](BOOT_CHECKLIST.md):

   ```sh
   # Arch
   cat /etc/victor-release
   # Debian / Pi
   cat /usr/share/victorlinux/image-facts
   ```

   Arch also prints this at the top of `victor-diag`. These files identify the image; they may not include the git commit, so keep the build manifest or the GitHub Actions run as well.

### Hardware and apps

3. Record the PC: make, model or board, CPU, GPU (Victorious's Radeon RX 6800 XT is the AMD Vulkan target), RAM, firmware (UEFI or BIOS), and whether Secure Boot is off (this ISO does not support Secure Boot).
4. For each phone: model, Android version, and API level. API level is in Settings → About phone (or Developer options). If you already use `adb` from a second computer, `adb shell getprop ro.build.version.sdk` and `ro.build.version.release` print the same facts. **[Likely]**
5. Record the **installed, signed** DroidCommand-AI and VictorSuite versions from each phone's App info screen (version name and version code). Do not invent package names here; copy what the phone shows.
6. After pairing (section 2), add the coordinator fingerprints and each phone's key fingerprint from the commands below. Do not paste pairing secrets or device credentials.

### Environment table

| Item | Value |
|---|---|
| Date and time (America/New_York) | |
| VictorLinux git commit (from the build manifest or Actions run) | |
| ISO or image filename | |
| ISO / image SHA256 | |
| Edition (Arch / Debian / Pi desktop / Pi headless) | |
| On-image identity (`/etc/victor-release` or `image-facts`) | |
| Boot mode (live USB / phone-as-USB / Debian installer preview) | |
| Persistence (VICTORDATA / chosen drive / temporary RAM session) | |
| PC hardware (CPU, GPU, RAM, firmware) | |
| Phone 1: model, Android, API, DroidCommand-AI version, VictorSuite version | |
| Phone 2 | |
| Phone 3 | |
| Phone 4 (optional) | |
| Coordinator URL and bind address (after section 1) | |
| Coordinator cert fingerprint (`fingerprint_sha256`) | |
| Coordinator SPKI pin (`spki_sha256`) | |
| Device IDs and `key_fingerprint` values | |
| LAN or mesh path used (no router port is opened) | |

## 1. Boot the edition

Follow the [boot checklist](BOOT_CHECKLIST.md) for writing the stick, firmware settings, first-boot login, and storage. Do not duplicate that work here. Come back to this page once the desktop (or headless shell) is up and persistent storage is decided.

**Installed OS.** A permanent install is not a verified, supported path yet. The Debian installer preview is experimental and must only be used on a disposable disk or VM; see [INSTALL_PREVIEW.md](../debian-edition/docs/INSTALL_PREVIEW.md). For this script, boot the live USB (or Pi image) with a `VICTORDATA` / `TORIDATA` volume. If you deliberately test the preview, say so in the environment table and keep it off any disk that holds real data.

### Coordinator startup, bind address, persistence

The fleet coordinator is **off by default and is not started at boot**. Local chat and inference do not depend on it. **[Certain]** in [FLEET.md](../fleet/docs/FLEET.md).

1. Confirm it is stopped:

   ```sh
   victor-fleet status
   ```

   Expect JSON with `"running": false` and a `persistence` object. If a data partition is mounted and writable, `persistence.durable` should be `true` and `reason` should mention the persistent data partition (Debian/Pi: under `/run/victor/root` → `VICTORDATA`; Arch: `data_root` from `/run/tori/persist.json` when `mode` is `persistent`). If you chose a temporary RAM session, `durable` is `false` and the reason says so. **[Certain]**

   A live OS root is never used as durable storage. If `durable` is `false`, you can still test pairing, but state is lost at reboot. Prefer a real data volume for this script.

2. Start it (current user, unprivileged). Either run `victor-fleet start`, or open the Control Center Fleet screen and press **Start**.

   - Arch: `victor-open`, then the **Fleet** tab.
   - Debian / Pi desktop: `victor-control`, then the **Fleet** tab.

3. Check status again:

   ```sh
   victor-fleet status
   ```

   Expect `"running": true`, `"network_enabled": false`, and `"bind": "127.0.0.1:19970"` (default port **19970**). The JSON also includes `fingerprint_sha256`, `spki_sha256`, `data_dir`, `job_counts`, and `durability_warning` (null when state is durable). Copy the fingerprints into the environment table. **[Certain]**

   On Arch, the Fleet card prints `running on 127.0.0.1:19970 (local-only)` plus `fingerprint sha256:…`. On Debian, the Fleet output box shows the same fields as JSON. A durability problem is shown as a warning in both UIs.

4. Phones cannot reach loopback. Enable one explicit address on your authorised LAN or private network, then restart:

   ```sh
   ip -4 -br addr
   victor-fleet config --enable-network 192.168.1.20
   victor-fleet stop
   victor-fleet start
   victor-fleet status
   ```

   Replace `192.168.1.20` with this PC's real address. Wildcard binds (`0.0.0.0` / `::`) are refused unless `allow_wildcard` is set deliberately in `config.json` — do not do that for this test. Nothing in VictorLinux opens a router port. Mesh is optional; any reachable private path is enough. **[Certain]**

   After the restart, `network_enabled` should be `true` and `bind` should be `YOUR_ADDR:19970`.

## 2. Pair one phone and get doctor ready

1. Create a single-use pairing payload (default lifetime 10 minutes):

   ```sh
   victor-fleet pair
   ```

   Or press **Pair phone** (Arch) / **Pair phone...** (Debian). The payload includes `coordinator_url`, `coordinator_fingerprint_sha256`, `coordinator_spki_sha256`, `pairing_secret`, `expires_in_s` (600), and the reminder to confirm the fingerprint before approving. **[Certain]**

   The Arch Fleet output spells this out as:

   ```
   PAIRING (single use, expires in 600s)
   Coordinator: https://ADDR:19970
   Verify this fingerprint matches the phone's screen BEFORE approving:
     <fingerprint>
   Pairing secret (type it on the phone):
     <secret>
   ```

2. On the phone, open DroidCommand-AI's fleet worker pairing flow, enter the URL and secret, and confirm that the fingerprint on the phone equals the one on the PC **before** you approve. **[Guessing]** the exact screen title and button labels; they live in DroidCommand-AI, not in this repository. The pairing secret is single-use. Never paste it into a chat, a model prompt, or a GitHub issue.

3. List devices and confirm the phone is paired:

   ```sh
   victor-fleet devices
   ```

   You should see a `dev-…` id, `"state": "paired"`, `"enabled": true`, and a `key_fingerprint`. Copy the id and fingerprint into the environment table. When the worker is online, `"connected": true`. **[Certain]**

4. Check live Terminal and One-shot readiness. This command does **not** run a shell command:

   ```sh
   victor-fleet doctor
   # or: victor-fleet doctor --device DEVICE_ID
   ```

   Success looks like this, and the process exits 0. **[Certain]**

   ```
   DEVICE_ID (PHONE_NAME): READY
     terminal: ready
     shell_oneshot: ready
     Next: victor-fleet exec DEVICE_ID --shell 'printf hello'
     The phone owner must approve the command in VictorSuite.
   ```

   Both scopes must be ready. A stale "ready" flag on an offline phone is not treated as ready: you get `NOT READY`, `Phone offline: open DroidCommand-AI and enable its paired fleet worker.`, and exit code **3**. No matching paired device exits **2**.

5. Optional, still one phone: prove the full path with a harmless, approval-gated command (no root):

   ```sh
   victor-fleet verify-shell DEVICE_ID
   ```

   Approve it in VictorSuite. Success prints `PASS: paired phone returned the exact approved command output and exit status 0.` and exits 0. A refusal or lost connection exits 4; mismatched output or a missing zero exit exits 5. **[Certain]** in the CLI. This is still not a substitute for the explicit `exec` cases in the next section.

## 3. Run `exec`, then a nonzero exit, then a denial

Work in a terminal on the PC so you can see stdout, stderr, and the exit code. The Control Center has no Exec button; use the CLI. **[Certain]**

Each request waits for approval on the phone (up to **120 seconds** on the coordinator; the desktop waiter waits up to **150 seconds**). While it waits, the CLI prints `waiting for the phone owner to approve…` on stderr. **[Certain]**

### 3a. Approved hello

```sh
victor-fleet exec DEVICE_ID --shell 'printf hello'
echo "exit=$?"
```

(`victor-fleet exec DEVICE_ID -- printf hello` is the same path.) Approve the **exact** command in VictorSuite. **[Guessing]** the on-phone button label.

Record:

- stdout: should be `hello` with no newline. **[Likely]** (`printf hello` does not add one)
- the CLI exit code: should be **0** (this is the command's exit status, not a generic "ok")
- that you approved it on the phone

### 3b. Nonzero exit

```sh
victor-fleet exec DEVICE_ID --shell 'printf nope; exit 3'
echo "exit=$?"
```

Approve it. Record stdout (`nope` is **[Likely]**) and a CLI exit code of **3**. A pass here means the coordinator reported the phone's real exit status, not a rewritten zero.

### 3c. Denial

```sh
victor-fleet exec DEVICE_ID --shell 'printf hello'
echo "exit=$?"
```

This time **deny** or refuse the prompt in VictorSuite. Do not just walk away (that is a timeout, section 4). Expect stderr of the form `command not run: denied (…)` and exit code **4**. The command must not have run; stdout should be empty. **[Certain]** for the CLI wording and exit code; **[Guessing]** the phone's deny-button label.

Privileged shells (`--privileged`) need a separate `terminal.root` grant and a separate approval. Do not use `--privileged` for these three cases.

## 4. Failure paths (must fail closed)

For each case: cause it as written, try a command or doctor check, and record what you saw. **Fail closed** means no silent success and no replay of an old approval or an old session. If something still succeeds, mark FAIL.

`victor-fleet exec` reports some of these as `ERROR: …` and exits **2** (the coordinator refused the request). Sessions that were already opened and then ended print `command not run: STATE (reason)` and exit **4**. A run with no exit status exits **5**. **[Certain]**

| # | Case | How to cause it | What fail-closed looks like |
|---|---|---|---|
| 4.1 | Disabled worker | `victor-fleet disable DEVICE_ID`, then `victor-fleet doctor --device DEVICE_ID` and `victor-fleet exec DEVICE_ID --shell 'printf hello'`. Re-enable with `victor-fleet enable DEVICE_ID`. Debian Fleet also has **Disable** / **Enable** (select the phone first). Arch shows no Enable/Disable buttons; use the CLI. | Doctor: `NOT READY`, `terminal` and `shell_oneshot` state `disabled`, action `enable it in the fleet list`, exit 3. Exec must not start a session (`capability_missing` / `disabled: this phone is disabled in the fleet`). **[Certain]** |
| 4.2 | Missing signing certificate or scope | On the phone, withhold or revoke VictorSuite trust, or the Terminal / One-shot permission, so the live capability is no longer `ready`. Then run `doctor` and `exec`. **[Guessing]** the exact DroidCommand / VictorSuite taps. | Doctor: `NOT READY`. Expected feature states include `untrusted` (action: `re-pair the app: its signing certificate is not trusted`), `permission_needed` (`grant the permission in VictorSuite/VictorSMS on the phone`), or `not_installed`. Exec must refuse (`capability_missing`). Restore trust/scopes and confirm doctor is READY before continuing. **[Certain]** for the coordinator states; **[Guessing]** for the phone UI. |
| 4.3 | Revoked trust | With the phone still paired, run `victor-fleet revoke DEVICE_ID`. Arch asks `Revoke this phone? Its credential stops working immediately.` Then `victor-fleet doctor --device DEVICE_ID` and a new `exec`, and try to use the old worker connection. | The credential is killed at once. A live shell, if one was open, ends immediately. Doctor has no usable READY device (revoked devices are not paired). Further worker calls should fail with `revoked` (HTTP 401). Re-pair is required. **[Certain]** |
| 4.4 | Unpair | Pair again if you revoked in 4.3, then `victor-fleet unpair DEVICE_ID`. There is no Unpair button in the Control Center; use the CLI. | Same coordinator path as revoke (`owner unpaired`): credential dies, live session ends, re-pair required. **[Certain]** |
| 4.5 | Wrong TLS pin | After a successful pair, the phone pins the coordinator's public key (SPKI SHA-256). Cause a mismatch, for example by pointing the phone at a different coordinator, or by stopping the coordinator, removing its `tls/` directory under `data_dir` from `victor-fleet status`, and starting again so a new certificate is issued. Then try to reconnect with the old pin. Re-pair afterwards if you destroyed the cert. | The phone must refuse the connection. TLS verification is never disabled. You must not get a successful `exec`. **[Certain]** that pinning is required; **[Guessing]** the exact phone error text. |
| 4.6 | Offline device | Turn off the phone's Wi-Fi, or close / disable the DroidCommand fleet worker, and wait a few seconds. Then `victor-fleet doctor --device DEVICE_ID` and `exec`. | Doctor: `NOT READY` and `Phone offline: open DroidCommand-AI and enable its paired fleet worker.` Exit 3. A stale ready flag is not enough. Exec must refuse (`offline`). **[Certain]** |
| 4.7 | Timeout (no approval) | `victor-fleet exec DEVICE_ID --shell 'printf hello'` and do nothing on the phone. | After **120 s** the session expires with reason `the owner did not approve in time`. CLI: `command not run: expired (…)` and exit 4. The command must not have run. **[Certain]** |
| 4.8 | Interrupted session | Start `exec` (or `victor-fleet terminal DEVICE_ID`), approve it, then either close the DroidCommand worker / drop the network mid-run, or close the PC command. | An open session whose phone stops polling for **12 s** ends as `disconnected` with reason `phone connection lost; input is never buffered or replayed`. The session never moves to another phone. Typed input is dropped, not queued. **[Certain]** |
| 4.9 | Cancel | Two useful checks. (A) One-shot or terminal: `victor-fleet terminals` to list sessions, then `victor-fleet terminal-close SESSION_ID` (ids look like `term-…`). (B) A plan or job: submit a small plan (section 5), then `victor-fleet cancel PLAN_ID` or `victor-fleet cancel JOB_ID`. Control Center **Cancel** is for a **plan**, not a shell. | The session ends and no further output is applied as success. A running **job** goes to `cancelling` until the phone confirms; only then is it `cancelled`. If the worker disappears, it becomes `cancelled_unconfirmed` — that is not a silent success. **[Certain]** |

After 4.3–4.5 you will probably need to pair again and get `doctor` READY before section 5.

## 5. Three or four phones

The coordinator allows at most **four** paired devices and at most **four** live terminal/one-shot sessions, with **one session per phone**. **[Certain]**

1. Pair three or four phones. Record each device id and fingerprint in the environment table.
2. `victor-fleet doctor` must show every phone READY (both `terminal` and `shell_oneshot`).
3. **Parallel jobs.** In separate terminals, run `victor-fleet exec DEVICE_A --shell 'printf hello'` and the same for DEVICE_B (and C if you have it). Approve each on its own phone. Record output and exit codes. Then, from the PC, submit a no-root batch-hash and approve the plan:

   ```sh
   mkdir -p /tmp/fleet-hash && printf 'a\n' > /tmp/fleet-hash/a.txt && printf 'b\n' > /tmp/fleet-hash/b.txt
   victor-fleet workflow batch-hash --root /tmp/fleet-hash --shards 4
   victor-fleet review PLAN_ID
   victor-fleet approve PLAN_ID
   victor-fleet jobs --plan PLAN_ID
   victor-fleet report PLAN_ID
   ```

   Debian Fleet can also do **Batch-hash folder...**, then **Review**, **Approve**, **Report**. Watch that jobs land on more than one phone when several are online. The report lists per-job state and artifacts (`shard-*.tar`, `index.json`, `combined-manifest.json`) with sizes and SHA-256. Worker-side results are as reported by the phone; the coordinator verifies artifact size and SHA-256 only. **[Certain]** for the commands and artifact names; **[Likely]** that a 2-file folder actually splits across phones.

4. **Reconnect.** Disable Wi-Fi on one phone, confirm doctor shows it offline, turn Wi-Fi back on, reopen the worker, and confirm it returns to READY without a new pairing. **[Likely]**
5. **Coordinator restart.** With phones still paired and, if possible, a plan in flight or just finished:

   ```sh
   victor-fleet stop
   victor-fleet start
   victor-fleet status
   victor-fleet devices
   victor-fleet doctor
   ```

   If persistence is durable, paired devices, plans and jobs are in `fleet.db` and should still be there. Phones reconnect and reconcile. **Terminal and one-shot sessions are not durable**: they live in memory only and do not survive the restart. That is expected, not a pass for "session continued". **[Certain]**
6. **Artifact transfer.** From `victor-fleet report PLAN_ID`, record artifact ids, names and SHA-256. Confirm files exist under `<data_dir>/artifacts/` (the `data_dir` in `status`). A later job can consume an earlier output with `victor-fleet workflow handoff` (job B takes job A's `output` artifact through the coordinator). A phone may download an artifact only if it produced it or holds an active assignment that lists it as an input. **[Certain]**

## 6. Control Center fleet UI (Arch and Debian)

Do this on the edition you booted. Repeat on the other edition if you have both images. The CLI remains the authority for `exec` output and exit status.

### What the screens actually have

Both editions: tab name **Fleet**. Coordinator is off until you press **Start**; local-only until you enable networking with `victor-fleet config --enable-network ADDR` (Debian help text says `victor-ctl fleet config --enable-network ADDR`).

| Control | Arch web (**Fleet** tab) | Debian / Pi desktop Tk (**Fleet** tab) |
|---|---|---|
| Start, Stop, Refresh | **Start**, **Stop**, **Refresh** | **Start**, **Stop**, **Refresh** |
| Pair | **Pair phone** | **Pair phone...** |
| Device line | name, state, paused/disabled, connected/offline, battery, thermal, root, job count | Same facts in the device list |
| Readiness | Under each phone: **Terminal**, **One-shot command**, **SMS drafts**, **Email drafts** (`ready` or the state plus an action) | Select the phone; the label under the list shows the same four features |
| Open a shell | **Open terminal** (only when Terminal is ready); approve on the phone | **Terminal...** (same rule); opens `xfce4-terminal` running `victor-fleet terminal ID` |
| Drafts | **Prepare draft…** → **Hand to phone for review** | **Draft message...** |
| Device actions | **Pause**, **Resume**, **Revoke** | Those, plus **Disable** and **Enable** |
| Plans | **Review**, **Approve**, **Report**, **Cancel** | The same, plus **Submit plan file...** and **Batch-hash folder...** |
| Bind / fingerprint / durability | Shown in the Fleet output area when you Refresh | Shown in the output box |

There is **no** Doctor, Exec, verify-shell, oneshot output, or exit-status view in either UI, and no button to retry a failed shell. Running sessions are not listed in the Fleet screen (`victor-fleet terminals` is the CLI). Arch has no Enable/Disable buttons (the API would accept them; the page does not show them). **[Certain]**

### Checks

1. **Readiness.** With a phone READY, Refresh (Arch) or select the phone (Debian) and confirm **Terminal** and **One-shot command** show `ready`. Disable the phone (CLI or Debian **Disable**) and confirm the UI shows `disabled`, then enable it again. Take the phone offline and confirm it shows `offline`.
2. **Running sessions.** Open **Open terminal** / **Terminal...**, approve on the phone, and confirm a terminal window appears. The Fleet page will not list the session; in another terminal run `victor-fleet terminals` and confirm the session is there, then close it with `victor-fleet terminal-close SESSION_ID` or `~.` in the terminal (Enter, then `~.`). **[Certain]**
3. **Error and retry.** Trigger a known failure (disabled phone, then **Open terminal**; or revoke). Arch shows a toast; Debian writes the error in the output box. There is no retry button for a shell. For plans, re-submit or use the CLI; a non-idempotent job that failed mid-run should go to `needs_review`, not silently rerun. **[Certain]**
4. **Approve / Cancel.** Submit a small plan (Debian **Batch-hash folder...**, or the CLI). In the UI press **Review**, then **Approve**, and later **Cancel** on a second plan or leftover jobs. Confirm `victor-fleet jobs` / **Report** match the UI.
5. **Output and exit status.** Run section 3's `exec` cases in a terminal **while the Fleet tab is open**. Confirm the UI still shows the phone connected and does not display a fake success. Record output and exit status from the CLI only.

Arch also has a **PC fleet · Mesh** card on the same tab (Debian: a separate **PC fleet** tab). That lists Mesh-tagged PCs. It is not the phone worker test. Online there means network visibility, not a verified SSH or desktop worker. Skip it unless you are also on Mesh.

## 7. USB boot and persistence

Follow [BOOT_CHECKLIST.md](BOOT_CHECKLIST.md) and [usb.md](usb.md) (Debian: [debian-edition/docs/USB.md](../debian-edition/docs/USB.md)). Writing a stick erases it.

### Flash drive

1. Write the ISO with the edition's documented tool (`scripts/make-usb.sh` for Arch; `provision-usb.py` for Debian). Prefer the Arch raw layout over Ventoy.
2. Boot the PC from that stick (UEFI preferred; Secure Boot off).
3. Confirm the boot checklist's storage checks, then repeat section 1's coordinator and `durable` checks on this stick's `VICTORDATA`.

### Phone as USB

A rooted phone can expose the ISO as a read-only gadget. Persistence must come from a **separate writable drive**, not from the phone. Keep the phone connected until the PC has shut down. See the boot checklist's Victorious Flash table. Firmware and gadget quirks are **[Guessing]** until you try them.

### Persistence on SSD or HDD

1. Use a `VICTORDATA` partition on the stick, or (Arch) a chosen existing SSD/HDD via the Storage tab / `victor-storage`. Debian/Pi storage is the `VICTORDATA` layout only.
2. Pair a phone, confirm `victor-fleet status` has `persistence.durable: true`, then shut down and reboot from the same media (and the same extra drive, if you used one).
3. After reboot, confirm storage is back, `victor-fleet status` still reports durable, and the coordinator is **stopped** (it does not autostart). Start it, then `victor-fleet devices` — the paired phone should still be listed. `doctor` should go READY once the worker reconnects, without a new pairing secret. **[Certain]** that state lives in `<data>/fleet/` when durable; **[Likely]** on real hardware.

If you booted a temporary RAM session, this section is BLOCKED, not a pass.

## 8. Separate permissions

Mesh, RustDeskV, the microphone, phone control (mirroring / keyboard), fleet shell, and AI execution are separate features. Each stays off until you turn that one on. Enabling one must not switch the others on. Privileged phone shells are separate again (`terminal.root` / `--privileged`). **[Certain]** in the manuals and FLEET.md.

On a fresh boot, **before** you start the fleet coordinator or join Mesh, record a baseline:

```sh
victor-fleet status          # running should be false
victor-mesh status           # not joined
victor-rustdeskv status      # host OFF, first-boot setup NOT DONE (or "not installed" if the image was built with --no-rustdeskv)
victor-mic status            # selected source only; you have not run `victor-mic serve`
```

On Debian also run `victor-ctl llama status` and confirm the model is not running. On Arch, confirm the Control Center **Dashboard** shows the model stopped (there is no `victor-ctl` on Arch). Do not launch `victor-phone` / **VictorLinux Phone**. Do not press Dashboard **Start** for the model.

Then, one at a time:

1. Start **only** the fleet coordinator (`victor-fleet start`, or Fleet → **Start**). Re-run the baseline commands. Mesh should still be not joined, RustDeskV still OFF, mic still not serving, model still stopped, phone mirroring still not running.
2. Stop the coordinator. If you use Mesh, join it from the **Mesh** tab / `victor-mesh` and check that fleet is still stopped, RustDeskV still OFF, and the model still stopped. Leave or disconnect when you are done if you do not need Mesh for the rest of the test.
3. Do not run `victor-rustdeskv setup` during this check (setup is what turns the host on). If RustDeskV was already set up on this data volume, `victor-rustdeskv disable` keeps it off, then confirm the other services did not start. **[Certain]** for the commands; only disable if you are willing to turn the host off.
4. Do not start `victor-mic serve` or the microphone screen. Starting fleet or Mesh must not begin a mic listen or print an offer line.
5. Confirm Dashboard / `victor-ctl llama status` still shows the model stopped after the steps above. Starting the model (if you later do) must not start fleet, Mesh, RustDeskV, or a phone shell. Remote inference does not allow tool execution on this PC. **[Certain]** in [MANUAL.md](MANUAL.md).

If any of those "others" come on by themselves, mark FAIL.

## 9. What to save, and what never to paste

### Save (sanitized)

- This script's environment table and the filled matrix.
- Commands you ran, stdout/stderr that are not secrets, and exit codes.
- `victor-fleet doctor` text, and `verify-shell` PASS/FAIL lines.
- Sanitized `victor-fleet status` and `devices` (keep ids, states, fingerprints; strip nothing else that looks like a secret — if a credential ever appears, delete it).
- `victor-fleet report PLAN_ID` and artifact SHA-256 values (not the artifact file contents unless they are the tiny hash fixtures you created).
- `victor-fleet logs` (audit events) and, if useful, a **redacted** tail of `victor-fleet logs --file`.
- Arch: `victor-diag` / `victor-check` (tokens that look like keys are redacted, but still read the file before you attach it). Debian/Pi: `victor-ctl diag show`.
- Short notes of what you tapped on the phone (no screenshots that show secrets or other people's data).

### Never paste

- Pairing secrets, device credentials, `attach_token` values, API keys, owner passwords, Mesh pre-auth keys, RustDeskV passwords or IDs you treat as private, hotspot or share passwords.
- Files from `secrets/`, TLS private keys under `data_dir/tls/`, or the raw `fleet.db`.
- Phone numbers, message bodies, SMS/email drafts, contact names, photos, and any other private device data.
- Full coordinator logs if they captured a secret (prefer the audit events, and cut anything sensitive).

Terminal and draft contents are not meant to be written to the fleet database or audit log, but treat logs as untrusted anyway.

### PASS / FAIL / BLOCKED matrix

Use **PASS** only when you saw the expected result on real hardware. **FAIL** if it misbehaved. **BLOCKED** if you could not run it (missing phone, no data volume, app build without the worker UI, and so on) — write the reason.

| ID | Step | Result (PASS / FAIL / BLOCKED) | Notes (exit codes, states, reasons) |
|---|---|---|---|
| 0 | Environment table completed | | |
| 1.1 | Edition booted; storage decided (see boot checklist) | | |
| 1.2 | Coordinator starts; bind and durable/warning are correct | | |
| 1.3 | `--enable-network ADDR` binds that address only | | |
| 2.1 | One phone paired with fingerprint confirmation | | |
| 2.2 | `victor-fleet doctor` shows both shell scopes READY | | |
| 2.3 | Optional `verify-shell` PASS | | |
| 3a | `exec --shell 'printf hello'` approved; output and exit 0 | | |
| 3b | Nonzero exit captured correctly | | |
| 3c | Denial: `command not run: denied`, exit 4, no output | | |
| 4.1 | Disabled worker fails closed | | |
| 4.2 | Missing cert / scope fails closed | | |
| 4.3 | Revoke fails closed | | |
| 4.4 | Unpair fails closed | | |
| 4.5 | Wrong TLS pin fails closed | | |
| 4.6 | Offline device fails closed | | |
| 4.7 | Approval timeout fails closed | | |
| 4.8 | Interrupted session: disconnected, no replay | | |
| 4.9 | Cancel (session and/or job) is honest | | |
| 5.1 | 3–4 phones paired; doctor READY on all | | |
| 5.2 | Parallel exec / batch-hash | | |
| 5.3 | Reconnect without re-pairing | | |
| 5.4 | Coordinator restart: durable state kept; live shells gone | | |
| 5.5 | Artifact transfer / report SHA-256 | | |
| 6.1 | Fleet UI readiness (Arch and/or Debian) | | |
| 6.2 | Running session visible via CLI; UI open-terminal works | | |
| 6.3 | UI error (and plan approve/cancel); no fake exec success | | |
| 7.1 | USB flash boot | | |
| 7.2 | Phone-as-USB (if tried) | | |
| 7.3 | Persistence on SSD/HDD or VICTORDATA across reboot | | |
| 8 | Mesh, RustDeskV, mic, phone control, AI stay separately permissioned | | |

### GitHub issue template

Open a new issue in [Victorious93/VictorLinux](https://github.com/Victorious93/VictorLinux/issues/new). Subject: `Fleet hardware acceptance — YYYY-MM-DD`. Paste the following, filled in. Attach sanitized logs as files if they are long. Do not paste anything from the "Never paste" list.

```md
## Fleet hardware acceptance

Date (America/New_York):
Operator:

### Environment
- VictorLinux commit:
- ISO / image SHA256:
- Edition and boot mode:
- Persistence:
- PC hardware:
- Phones (model, Android/API, DroidCommand-AI version, VictorSuite version):
- Coordinator bind / cert fingerprint / SPKI:
- Device IDs and key fingerprints:

### Matrix
(paste the filled PASS/FAIL/BLOCKED table)

### Evidence
- doctor / verify-shell / exec outputs and exit codes:
- failure-path states and reasons:
- plan id and artifact SHA-256:
- links or attached sanitized logs:

### Gaps and UI notes
(for example: missing Exec in the Control Center, phone screens that did not match this script, BLOCKED reasons)

### Secrets check
I have removed pairing secrets, credentials, tokens, passwords, keys, and private device data.
```
