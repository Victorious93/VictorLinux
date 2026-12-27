# VictorLinux Linux compute worker (first execution milestone)

The existing VictorLinux fleet coordinator remains the only scheduler. A remote Linux PC or Pi can voluntarily run the same authenticated worker exchange protocol as DroidCommand AI, using distinct Linux operations. No inbound service is opened by the worker, and it never starts automatically at boot. This is a real worker implementation, not the Mesh peer dashboard's discovery-only status.

## Set up

1. On the primary PC, start `victor-fleet` and explicitly enable networking on its private Mesh or LAN IP. Use a Headscale ACL / firewall allowing only authorized workers. Use `victor-fleet pair` and read the coordinator certificate fingerprint directly from the primary PC. Do not trust a fingerprint supplied by an unknown intermediary.
2. On a secondary VictorLinux PC, choose writable persistent VictorLinux storage. Use a separate USB installation for each machine; never clone an enrolled identity. As the normal owner (not sudo):

```sh
victor-linux-worker enroll --url https://100.64.0.1:19970 --fingerprint YOUR_VERIFIED_64_HEX_FINGERPRINT --name pc-01
victor-linux-worker status
victor-linux-worker health
victor-linux-worker run
```

If the coordinator already has its maximum number of paired devices (4 by default), enrollment stops with "The fleet is full" and stores nothing. The pairing secret is not used up: revoke a device you no longer use with `victor-fleet revoke`, then run the same `enroll` command again. Other refusals name the protocol error code, for example `HTTP 413 (too_large)`.

Replace the example IP, port and fingerprint with the primary PC's actual values. Paste the short-lived pairing secret at the hidden prompt. Only explicit private IP addresses are accepted. The worker uses a new EC key and the existing proof-of-possession protocol; it verifies the full certificate SHA-256 pin before sending the secret or bearer credential. A certificate change stops the worker; don't bypass it. The private journal lives under the resolved persistent fleet directory in `linux-worker/`, with mode 0700 and private credential files. The coordinator's existing paired-device quota counts Linux and Android devices together.

3. For the optional file checksum operation, stop and restart the worker with `victor-linux-worker run --workspace /path/to/dedicated/workspace`. Only explicitly selected trusted workspace contents may be hashed. Use a workspace containing no secrets, not a shared writable directory or a mount containing other users' data. Scope is not a full OS sandbox, and no shell executor is offered. The default session grants no file access.

## Available jobs

| Operation | Arguments | Result |
|---|---|---|
| `linux.hardware` | `{}` | CPU/RAM/GPU PCI IDs and root filesystem inventory |
| `linux.hash_text` | `{"text":"example"}` (max 16 KiB UTF-8) | SHA-256 and byte count |
| `linux.hash_file` | `{"path":"relative/file.txt"}` | SHA-256 and byte count (optional workspace, 16 MiB maximum, no symlink or hardlink traversal) |

No arbitrary code, root, remote shell, general artifact input, arbitrary file uploads or Android UI operations are supported by this worker. Allowlisted development jobs stay off until the owner opts in (below). The opt-in operations below can stage a verified input temporarily and, for the copy operation only, upload it back to the same paired coordinator. Model inference is opt-in (below). Started with `--accept-inputs`, the worker also offers `linux.hash_input`: a job with exactly one input and no arguments. It downloads that input over the pinned connection (16 MiB limit, size and SHA-256 checked), returns `sha256` and `bytes`, and deletes the copy. The coordinator only marks this operation successful when both values match the finalized input artifact. A mismatch or missing input records a failure, not a result. This checks receipt consistency, not proof against a worker that already knows the expected digest. An interrupted download is retried while the lease is valid. A cancel is only seen after the download finishes. Without the flag the operation is not offered. Started with `--accept-outputs`, the worker also offers `linux.copy_input`: the same single input, uploaded back unchanged as the attempt's result file `copy` (16 MiB limit; the result carries `sha256` and `bytes`). The worker checks for coordinator cancellation or revocation and for expiry before starting the upload. In-flight transfers are not interrupted. The worker commits each of at most three upload starts per attempt to its journal before uploading. Restarting does not reset that budget. If an upload response is lost, a failure can mean the coordinator already stored the file. It exists to exercise result uploads and has only been run against a local test coordinator. The Control Center lists whatever operations a worker currently advertises, including this one when it is offered. GPU IDs are not proof of inference readiness. Linux operations are named distinctly, so an Android phone that does not report them will not be selected.

Example plan to submit on the coordinator:

```json
{"title":"PC inventory and checksum","jobs":[
  {"key":"inventory","op":"linux.hardware","args":{},"idempotent":true},
  {"key":"checksum","op":"linux.hash_text","args":{"text":"test"},"idempotent":true}
]}
```

Save to a file, then use `victor-fleet submit FILE`, review and approve the returned plan, and inspect the report. Multiple enrolled Linux peers can be selected by the existing least-loaded scheduler or explicit device pin. No additional coordinator or queue is introduced.

### Local model jobs (`inference.run`, opt-in)

Start the llama-server yourself, then name it and the one model jobs may use:

```sh
victor-linux-worker run --model-port 8080 --model YOUR_MODEL_ALIAS [--model-key-file FILE]
```

Without both `--model-port` and `--model` the worker never offers `inference.run`. Add `--ai-budget-mb N` to set the owner AI memory cap in MiB (`N << 20` bytes). The worker reports `vos_resources.ai_budget_bytes` as `min(owner cap, MemAvailable - 1 GiB headroom)` and never raises the figure above that free-RAM budget. `N` must be a positive integer; `0` or a negative value is refused with a non-zero exit before the worker contacts the coordinator. The older `--ai-budget-cap-mib N` flag still works (needs `--model-port`; `0` to `16777216`) and cannot be combined with `--ai-budget-mb`. Changing `--ai-budget-mb` changes the host-approval policy digest, so a worker started with `--require-host-approval` must be approved again after the cap changes. The name, arguments and result match the Android worker's operation in droidcommand-AI:

| Arguments | Result |
|---|---|
| `{"model_id":"YOUR_MODEL_ALIAS","prompt":"...","max_tokens":256}` (prompt 1-8192 characters, `max_tokens` optional, 1-512) | `{"output":"...","truncated":false}` (at most 2000 characters) |

The worker connects only to `127.0.0.1`, uses only the named alias (and only while the server lists it), and starts or downloads nothing. Before sending a prompt it asks the server for its per-slot context size (`/props`), applies the server's chat template (`/apply-template`) and counts tokens (`/tokenize`); a request that does not fit is refused, and so is a server that cannot report these. Point it at llama-server's own port: the VictorLinux gateway does not forward `/apply-template`, and router mode does not report a context size.

Generation is limited to 120 seconds (less if the job has an earlier deadline). Heartbeats continue while it runs, and a coordinator cancel, a revocation or Ctrl-C stops it. A timed-out or cancelled answer is never reported as success. Availability is checked when the worker first connects and again every 60 seconds while it is idle (not during a generation); a change is sent to the coordinator in a new `hello`, so there is no need to restart the worker after changing the loaded model. Without `--require-inference-approval`, starting the worker with a model named is the owner's standing consent for that session, and coordinator plan approval still applies. With `--require-inference-approval`, each `inference.run` assignment sends `approval_needed` naming the model, prompt length and `max_tokens` (not the prompt text) and waits for an explicit local owner decision (`victor-linux-worker approve-inference --job JOB --attempt N` or `deny-inference`) while heartbeats, cancellation and revocation continue. The local model is not called if the owner denies, the job is cancelled, the device is revoked, or the wait times out (120 seconds, or sooner if the lease or deadline ends). `--require-inference-approval` needs `--model-port` and `--model`. Foreground `run` without these new flags is unchanged. Prompts are kept in the worker journal and answers go to the coordinator, so do not send secrets. Tried against a real CPU llama-server only with a random-weight test model (see below), never with a trained model. The `--ai-budget-mb` and `--require-inference-approval` paths have been checked with Python tests and a local coordinator only; they have not been run on a physical PC.

### Allowlisted development jobs (`dev.run`, opt-in, owner-approved)

Development jobs stay off. The worker offers `dev.run` only when started with **both** `--allow-dev-jobs` and `--dev-workspace DIR`. `DIR` must be a prepared Stage 2A workspace that already passes `dev_jobs.validate_workspace` (private 0700 directory, owner-owned `workspace.json`, checkout inside the workspace, no symlinks). `--dev-workspace` is separate from `--workspace`, which still only enables `linux.hash_file`. `--allow-unsandboxed-local` is accepted only together with those two flags, and only when the owner passes it; it is never enabled by default. If `bwrap --unshare-net` or `unshare -Urn`/`-rn` cannot isolate the network, jobs fail closed unless that unsandboxed flag is set.

```sh
victor-linux-worker run --allow-dev-jobs --dev-workspace /path/to/prepared/workspace
# only when the owner explicitly accepts local testing without network isolation:
victor-linux-worker run --allow-dev-jobs --dev-workspace /path/to/prepared/workspace --allow-unsandboxed-local
```

Every `dev.run` assignment waits for a local owner decision. There is no flag to skip that gate, and a remote request cannot approve, skip or weaken it. The worker sends `approval_needed` naming the profile, extra-argument count and timeout (not workspace paths) and waits while heartbeats, cancellation and revocation continue. Approve or deny on the worker machine:

```sh
victor-linux-worker approve-dev --job JOB --attempt N
victor-linux-worker deny-dev --job JOB --attempt N
```

Denial, cancel, revoke, an unreadable decision, or a wait that exceeds 120 seconds (or the lease/deadline, if sooner) fails closed and does not start the job. Coordinator plan approval still applies.

| Arguments | Result |
|---|---|
| `{"profile":"git-status"}` | bounded receipt: `profile`, `exit_code`, sanitized `stdout`/`stderr`, truncation flags, `sandbox`, `network_isolated` |
| `{"profile":"python-compile","args":["ok.py"]}` | same shape |
| optional `"timeout"` | integer seconds, 1–300; also bounded by the job deadline and lease |

Only the named profiles from `dev_jobs.py` are accepted: `git-status`, `git-diff-stat`, `pytest`, `unittest`, `python-compile`. Unknown profiles, arbitrary commands, shell metacharacters, path traversal, absolute paths, extra argument keys, root execution and a missing or unconfigured workspace are refused. The worker calls `dev_jobs.run_job` directly, so timeout, CPU/file-size limits, process-group kill on cancel or timeout, 64 KiB output caps, redaction and network isolation stay in force. Local workspace paths and argv are not copied into the coordinator result.

This path has been checked with Python tests and a real local coordinator (TLS + SQLite) against a synthetic temporary workspace. It has not been booted on real hardware, and it is not a general remote code execution API.

### Narrowing inference.run per device (Model Link)

The owner can give one paired device its own alias allowlist, requests-per-minute cap, and pause without changing the others. Until a policy is set, behaviour is unchanged.

```sh
victor-fleet model-link set DEVICE_ID --models YOUR_MODEL_ALIAS --rpm 30
victor-fleet model-link pause DEVICE_ID
victor-fleet model-link clear DEVICE_ID
```

A paused model link blocks `inference.run` only. Revoke still uses `victor-fleet revoke`. Phones that chat with the PC use the gateway contract in [docs/model-link.md](../../docs/model-link.md), not this job. Do not send the fleet device credential to the inference gateway.

## Optional systemd user service (opt-in, not installed)

[`fleet/systemd/user/victor-linux-worker.service`](../systemd/user/victor-linux-worker.service) is a template for running the foreground worker as a systemd **user** service. Nothing installs, links or enables it: `fleet/install.sh` does not ship it, and the worker still never starts at boot by itself. To use it, enroll by hand first (above), approve this machine, copy the file to `~/.config/systemd/user/`, then run `systemctl --user enable --now victor-linux-worker`. Stop it with `systemctl --user disable --now victor-linux-worker`; revoke host approval with `victor-linux-worker revoke-host`; revoke the worker on the primary PC with `victor-fleet revoke`, which ends the loop.

```sh
victor-linux-worker approve-host
victor-linux-worker health
# after editing ExecStart flags, approve again with the same flags
victor-linux-worker revoke-host
```

`--approve-host`, `--revoke-host` and `--health` are accepted as aliases. `health --json` prints the same fields. Health reports enrollment, whether a coordinator pin is stored, host-approval match, and the owner-approved policy summary. It never prints the device credential, pairing secret, coordinator pin value, or private key.

The unit runs `victor-linux-worker run --require-host-approval`. That flag fails closed, with no coordinator contact, unless this machine has a private approval file bound to the enrolled device, the state directory, the local machine identity (`/etc/machine-id` or `/var/lib/dbus/machine-id`) and the approved policy digest. Copied state on an unfamiliar USB host, a missing machine-id, or a policy that no longer matches `ExecStart` is refused. Foreground `victor-linux-worker run` without the flag remains supported. Inference, `--accept-inputs`, `--accept-outputs` and `--workspace` stay separate owner decisions you add to `ExecStart` one at a time. Exit status 2 (not enrolled, revoked, host not approved, copied state, certificate pin mismatch, journal or storage trouble) is never restarted; other failures restart after 30 s, at most 5 times in 10 minutes. An unreachable coordinator is handled inside the worker by its own backoff. Static checks of the file are in `fleet/tests/test_linux_worker_unit.py`; the unit has not been started under a real systemd user manager, and a Debian or Arch edition has not been booted with it.

## Recovery and limits

The worker persists incoming assignment records and outgoing messages in its own SQLite WAL journal, waits for the coordinator ACK receipt before executing, and commits a result before sending it. Completed attempts aren't rerun; a crash before the local result commit can repeat a bounded read. No exactly-once execution is claimed. Cancellation received before execution prevents it; synchronous short reads cannot be interrupted by a new network message until the read returns, while a model generation can. Pending messages survive a restart; stale/expired attempts fail rather than execute. Network outages retry with bounded polling; authorization or pin failures stop the worker. Ctrl-C stops polling. The coordinator may see a stopped worker as online until its existing timeout expires. Revoke the device from the primary PC when retiring a USB or if the media is lost. Do not erase its journal and reuse the identity. An authorized owner can stop the process and revoke before provisioning a replacement.

Local journals retain assignment records; do not put sensitive prompts or secrets in jobs. When the worker starts, it deletes finished (done, abandoned or cancelled) attempts whose original lease expired more than 7 days earlier; a replay of one is refused by the lease check. Unfinished attempts and cancel markers received without an assignment are kept. Deleted rows are not securely erased from disk, and a worker left running continuously prunes only at its next start. This implementation is foreground-only. Next steps: inference with a trained model on a real PC, cancellable build jobs in an isolated workspace, authenticated artifacts, per-platform UI indicators, and hardware acceptance on the actual private fleet.

## Verification

CI runs unit tests plus a real TLS/SQLite coordinator integration with two independent Linux worker identities, approval, execution, durable result recovery, pin refusal, cancellation and revocation. Unit tests also cover refusal of assignments with an expired deadline, expired lease or wrong fence (a `fail` with no side effects, never executed) and rejection of a changed replay of an existing attempt. `fleet/tests/test_linux_worker_resources.py` checks that `--ai-budget-mb` caps the reported budget and rejects non-positive values. `fleet/tests/test_linux_worker.py` checks that `--require-inference-approval` runs an approved job and refuses a denied or cancelled job without calling the local model. `fleet/tests/test_linux_fleet_mixed.py` checks that an owner-capped worker is not given an over-cap job that a larger worker accepts. `fleet/tests/test_linux_worker_dev_jobs.py` checks that `dev.run` stays off by default, waits for owner approval, runs allowlisted profiles in a synthetic workspace, and refuses unknown profiles, path escape, a missing workspace, timeout and cancel. These tests run on the CI runner with Python and a local coordinator; they do not demonstrate physical multi-PC networking, automatic worker startup, a real llama-server under these flags, or a physical PC. Do not claim a production distributed AI fleet until the remaining integrations and hardware acceptance gates pass.

## Testing against a real llama-server (optional)

CI uses a scripted stand-in. To check the client and worker against a real server, build `llama-server` from the llama.cpp revision pinned in `.ci/options.ini`, then:

```sh
python3 fleet/tests/make_test_gguf.py /path/to/llama.cpp /tmp/tiny.gguf   # needs numpy; random weights
llama-server -m /tmp/tiny.gguf --alias tiny --host 127.0.0.1 --port 18391 -c 512 --parallel 1 &
VICTOR_LLAMA_TEST_PORT=18391 python3 -m unittest discover -s fleet/tests -p 'test_local_inference_real.py' -v
```

The model's output is noise, so this checks the protocol only, not quality, speed or GPU backends. The cancel and deadline tests expect generation of 400 tokens to take more than about 0.2 s.

## Owner-selected checksum handoff

On the local coordinator, use `victor-fleet workflow checksum --file /path/to/synthetic.txt --device DEVICE_ID` for one explicitly selected regular file of at most 1 MiB and one paired Linux worker opted in with `--accept-inputs`. This command proposes a plan even if global auto-approval is enabled. Review and approve it locally using the existing `victor-fleet review` and `victor-fleet approve` commands. The coordinator checks the selected bytes again at approval time and refuses input that changed. Only the named worker receives the artifact reference and temporary bytes; its assignment contains no original source path. Use disposable synthetic files until the named physical worker has been independently tested. The proposal gateway cannot stage the file or exercise this owner operation.

### VictorRoute preview

Run this on the coordinator as the owner. Use `victor-fleet status` to find the paired device ID and the alias advertised under `capabilities.operations.inference.run.model_id`. Replace the sample values with measurements from the same task and evaluation set for each candidate.

```bash
victor-fleet victorroute - <<'JSON'
{
  "app": "VictorSMS",
  "task": "draft",
  "candidates": [
    {"device": "example-pc", "model_id": "victor-local", "passed": 94, "total": 100,
     "p95_ms": 1250, "estimated_bytes": 2147483648}
  ]
}
JSON
```

A JSON filename also works. Supply 1–64 distinct device and model pairs. Use the 95th percentile response time in milliseconds and estimated memory in bytes. Keep prompts and personal messages out of the file. The private admin socket returns a recommendation, eligible alternatives and reasons for exclusion. A null selection means no candidate qualified. The preview never submits jobs, contacts providers, races prompts or changes policy. Activation stays a separate owner-controlled step.

The coordinator rechecks normal scheduling and Model Link restrictions, requires a reported AI memory budget and matching model alias, then filters scores below 90%. Higher pass rates win, followed by lower latency, ordinary fleet placement and stable IDs. App and task label the supplied measurements. The owner must verify sample size, comparability and model version. Scores are self-reported and confer no approval. Recheck after any model change.

Optional candidate fields may include `sample_age_s` or `sampled_at_ms`, `ttft_ms` or `first_token_ms`, `estimated_vram_bytes`, `complexity` (1–5) and `cloud`. Optional request fields may include `max_sample_age_s` (default 86400 when a sample age is present), `privacy` (`fleet`, `private` or `local-only`), `allowed_devices`, `pin_device`, `pin_model`, `complexity`, `require_vram`, `min_battery` and `now_ms`. Unknown fields are still rejected. Legacy files that send only `app`, `task` and the original candidate fields keep the previous ranking and exclusion reasons.

When those extra fields or live worker reports are present, the preview also excludes stale scores, unavailable workers, missing VRAM data, thermally throttled or overheating workers, low-battery discharging peers, private tasks aimed at disallowed or cloud peers, unsupported task complexity, and pinned models or workers that are disconnected or ineligible. A failed pin returns no selection instead of falling back to another worker. There is no cloud fallback. Each candidate is listed in `details` with availability, sample age, first-token latency and the rejection reason when excluded.

A candidate may also carry an `evidence` object describing how its numbers were measured: `model_revision`, `runtime`, `quantization`, `worker_class`, `method` (each 1–80 characters of letters, digits and `. _ : + @ = , ( ) -` and inner spaces, no paths) and `context` (a whole number from 1 to 10000000). All six fields are required when `evidence` is present, and an incomplete or malformed object rejects the whole request. It is shown in that candidate's details and never changes eligibility or ranking; a candidate without it is handled exactly as before. Added 2026-12-27; synthetic tests only.

`fleet/tests/test_victorroute.py` compares these recommendations with current scheduler placement on fixed synthetic tasks. Those tests report quality, latency and failure rate. They are software simulations only and are not measurements from paired hardware.

Linux workers advertise their configured alias when available. Normal scheduling skips workers advertising a different alias. Older workers without an alias retain their previous scheduling behavior and are excluded from previews.
