# VictorLinux Linux compute worker (first execution milestone)

The existing VictorLinux fleet coordinator remains the only scheduler. A remote Linux PC or Pi can voluntarily run the same authenticated worker exchange protocol as DroidCommand AI, using distinct Linux operations. No inbound service is opened by the worker, and it never starts automatically at boot. This is a real worker implementation, not the Mesh peer dashboard's discovery-only status.

## Set up

1. On the primary PC, start `victor-fleet` and explicitly enable networking on its private Mesh or LAN IP. Use a Headscale ACL / firewall allowing only authorized workers. Use `victor-fleet pair` and read the coordinator certificate fingerprint directly from the primary PC. Do not trust a fingerprint supplied by an unknown intermediary.
2. On a secondary VictorLinux PC, choose writable persistent VictorLinux storage. Use a separate USB installation for each machine; never clone an enrolled identity. As the normal owner (not sudo):

```sh
victor-linux-worker enroll --url https://100.64.0.1:19970 --fingerprint YOUR_VERIFIED_64_HEX_FINGERPRINT --name pc-01
victor-linux-worker status
victor-linux-worker run
```

Replace the example IP, port and fingerprint with the primary PC's actual values. Paste the short-lived pairing secret at the hidden prompt. Only explicit private IP addresses are accepted. The worker uses a new EC key and the existing proof-of-possession protocol; it verifies the full certificate SHA-256 pin before sending the secret or bearer credential. A certificate change stops the worker; don't bypass it. The private journal lives under the resolved persistent fleet directory in `linux-worker/`, with mode 0700 and private credential files. The coordinator's existing paired-device quota counts Linux and Android devices together.

3. For the optional file checksum operation, stop and restart the worker with `victor-linux-worker run --workspace /path/to/dedicated/workspace`. Only explicitly selected trusted workspace contents may be hashed. Use a workspace containing no secrets, not a shared writable directory or a mount containing other users' data. Scope is not a full OS sandbox, and no shell executor is offered. The default session grants no file access.

## Available jobs

| Operation | Arguments | Result |
|---|---|---|
| `linux.hardware` | `{}` | CPU/RAM/GPU PCI IDs and root filesystem inventory |
| `linux.hash_text` | `{"text":"example"}` (max 16 KiB UTF-8) | SHA-256 and byte count |
| `linux.hash_file` | `{"path":"relative/file.txt"}` | SHA-256 and byte count (optional workspace, 16 MiB maximum, no symlink or hardlink traversal) |
| `linux.hash_input` | `{"name":"output"}` plus a job `inputs` entry | SHA-256, byte count and name of an input artifact as received (see [Artifacts](#input-and-result-artifacts)) |
| `inference.linux_chat` | see [Local model inference](#local-model-inference-opt-in) | Generated text, finish reason, token usage, elapsed time, SHA-256 of the text (opt-in only) |

All operations are read-only on the worker machine. No arbitrary code, root, remote shell, Android UI operations or development builds are supported by this worker yet. Artifacts are limited to the two operations described below. Model inference is available only when the owner turns it on (below). GPU IDs are not proof of inference readiness. Linux operations are named distinctly, so an Android phone that does not report them will not be selected.

Example plan to submit on the coordinator:

```json
{"title":"PC inventory and checksum","jobs":[
  {"key":"inventory","op":"linux.hardware","args":{},"idempotent":true},
  {"key":"checksum","op":"linux.hash_text","args":{"text":"test"},"idempotent":true}
]}
```

Save to a file, then use `victor-fleet submit FILE`, review and approve the returned plan, and inspect the report. Multiple enrolled Linux peers can be selected by the existing least-loaded scheduler or explicit device pin. No additional coordinator or queue is introduced.

## Local model inference (opt-in)

Off by default. The owner turns it on for one local llama.cpp server and one model when starting the worker:

```sh
victor-linux-worker run --inference-endpoint http://127.0.0.1:18081 --inference-model YOUR_MODEL_ID \
    [--inference-max-tokens 512] [--inference-timeout 120] [--inference-key-file ~/.config/victor/llama.key]
```

- **Endpoint:** plain HTTP on a loopback IP with an explicit port only (`127.0.0.1` or `[::1]`). On the Arch edition the Control Center's llama.cpp upstream listens on `127.0.0.1:18081`; on Debian/Pi use the port from the AI settings (default 8080). Remote hosts, host names and TLS endpoints are refused, so a job can never make the worker reach another machine.
- **Model:** use the id exactly as `curl http://127.0.0.1:PORT/v1/models` lists it. The worker refuses to start if the server does not list it, re-checks every 30 s, and only advertises `inference.linux_chat` while the model is listed. Jobs cannot pick another model, and the worker never downloads or loads models.
- **Key file:** only if the server was started with `--api-key-file`. It must be a regular file you own with mode 0600.
- **Memory reserve:** `--inference-reserve-mb` (default 1024) is kept out of the AI budget the worker reports (below).
- **Limits:** `--inference-max-tokens` (1..8192, default 512) caps every job; `--inference-timeout` (5..900 s, default 120) is the wall-clock limit per job, shortened further by the job's own deadline. Output is cut at 64 KiB of text (`truncated: true`, `finish_reason: "output_cap"`).

Job arguments (anything else is refused before the model is called):

| Key | Required | Meaning |
|---|---|---|
| `messages` | yes | 1..32 `{"role": "system"\|"user"\|"assistant", "content": "text"}`, at least one non-empty user message, 48 KiB total |
| `max_tokens` | no | 1..the worker's cap (default: 256 or the cap, whichever is lower) |
| `temperature` | no | 0..2 |
| `seed` | no | 0..2^31-1 |
| `model` | no | must equal the owner-selected model |
| `input` | no | name of one of the job's input artifacts (UTF-8 text); sent as a user message `Input document:\n…` just before the last message, counted in the 48 KiB |
| `save_output` | no | `true` uploads the generated text as the result artifact `output`, for later jobs |
| `estimated_bytes`, `min_ai_budget_bytes` | no | scheduler hints (see [VICTORIOUSOS_RESOURCES.md](VICTORIOUSOS_RESOURCES.md)); never sent to the model |

No tools, function calling, grammars, URLs, images or MCP options are accepted or forwarded. Example plan:

```json
{"title":"Summarise","jobs":[{"key":"ask","op":"inference.linux_chat","idempotent":true,
  "args":{"messages":[{"role":"user","content":"Summarise: ..."}],"max_tokens":200,"temperature":0.2}}]}
```

Behaviour:

- Generation runs on a background thread and is streamed, so the worker keeps heartbeating (the coordinator lease stays alive) and a coordinator **cancel** closes the stream at once. At the pinned llama.cpp commit, `llama-server` ties each request's stop condition to the HTTP connection being closed and cancels the remaining work (source: `tools/server/server-http.cpp`, `server-queue.cpp`); this has not yet been observed at runtime. The optional `RealLlamaServerTests` (set `VICTOR_LLAMA_SERVER` and `VICTOR_LLAMA_MODEL`) stream from a real server and check the slot is freed after an abort, but the abort check skips itself if the model finishes too quickly, as the tiny `tests/fetch_vm_model.sh` fixture does. The server may omit token `usage` in streamed responses; it is then absent from the result.
- Revocation, a certificate-pin change, Ctrl-C or any fatal worker error also stops the generation.
- A worker that stops mid-generation does **not** rerun it on restart: it reports `internal` with `side_effects: "none"`, and the coordinator's normal retry policy decides.
- Failures are reported as `executor_unavailable` (server down or model gone), `deadline_exceeded` (time limit) or `permission_denied` (arguments outside policy). Server error bodies are not forwarded, so prompts are not echoed into error messages.
- One job at a time (`max_concurrent` stays 1).
- **Memory telemetry:** with inference on, every hello and heartbeat carries a [`vos_resources`](VICTORIOUSOS_RESOURCES.md) block: RAM total and `MemAvailable` from `/proc/meminfo`, swap, memory pressure (PSI `avg10`) when the kernel exposes it, the model id (if at most 128 characters), `tasks_running`, and `ai_budget_bytes` = `MemAvailable` − reserve (never negative). The coordinator then skips this worker for an inference job whose `estimated_bytes` exceeds that budget and prefers workers with more budget. If memory cannot be read, the block is left out and the coordinator stops placing inference here until a fresh report arrives. `thermal` is always `unknown` (Linux has no portable severity scale; the coordinator does not block `unknown`), and `gpu_memory` is `unknown`: GPU/VRAM is not measured. The model's weights and context are already loaded by `llama-server`, so `estimated_bytes` should describe extra memory a job needs, which for llama.cpp is usually small; the budget mainly keeps jobs off machines under memory pressure.
- **Privacy:** prompts and generated text are stored in the worker's private journal and the coordinator database like any job arguments and results. Don't send secrets.

## Input and result artifacts

Artifacts use the coordinator's existing endpoints and checks: an upload is accepted only for the worker's current attempt (size and SHA-256 re-verified, per-file limit and store quota), and a download only by the producer or a device holding an active assignment that lists the artifact as an input. Nothing moves directly between workers.

- **Inputs** are accepted only by `linux.hash_input` and `inference.linux_chat`; any other operation with `inputs` fails without downloading. At most 8 inputs, 16 MiB each, 64 MiB per job; names are plain file names. Before the job runs, each input is downloaded over the pinned TLS connection into a private per-attempt directory (`linux-worker/staging/`, mode 0700), created without following symlinks, and kept only if its size and SHA-256 match the assignment (and the coordinator's headers). A failed check discards the file and fails the job with `bad_request`; a network interruption discards the partial download and retries on the next cycle. Staged files are deleted when the attempt ends, and all staging is cleared when the worker starts.
- **Result:** `inference.linux_chat` with `save_output: true` uploads the generated text as `output` before reporting completion. If the coordinator is unreachable, the finished text is kept in memory and the upload retried; if the worker stops first, the attempt is reported as interrupted (not rerun). If the coordinator refuses the upload, the job fails with `executor_unavailable`.

Example: a phone job produces `output`; a Linux PC summarises it and stores the summary for a later step:

```json
{"title":"Summarise phone output","jobs":[
  {"key":"collect","op":"YOUR_PHONE_OP","args":{}},
  {"key":"summary","op":"inference.linux_chat","deps":["collect"],"inputs":[{"job":"collect","name":"output"}],
   "args":{"input":"output","save_output":true,"messages":[{"role":"user","content":"Summarise the document."}]}}]}
```

## Recovery and limits

The worker persists incoming assignment records and outgoing messages in its own SQLite WAL journal, waits for the coordinator ACK receipt before executing, and commits a result before sending it. Completed attempts aren't rerun; a crash before the local result commit can repeat a bounded read. No exactly-once execution is claimed. Cancellation received before execution prevents it; synchronous short reads cannot be interrupted by a new network message until the read returns. Pending messages survive a restart; stale/expired attempts fail rather than execute. Network outages retry with bounded polling; authorization or pin failures stop the worker. Ctrl-C stops polling. The coordinator may see a stopped worker as online until its existing timeout expires. Revoke the device from the primary PC when retiring a USB or if the media is lost. Do not erase its journal and reuse the identity. An authorized owner can stop the process and revoke before provisioning a replacement.

Local journals retain assignment and result records (including inference prompts and outputs); do not put sensitive prompts or secrets in jobs. When the worker starts, it deletes finished (done, abandoned or cancelled) attempts whose original lease expired more than 7 days earlier; a replay of one is refused by the lease check. Unfinished attempts and cancel markers received without an assignment are kept. Deleted rows are not securely erased from disk, and a worker left running continuously prunes only at its next start. This implementation is foreground-only. Next steps: GPU/VRAM and temperature telemetry, cancellable build jobs in an isolated workspace, per-platform UI indicators, and hardware acceptance on the actual private fleet.

## Verification

CI runs unit tests plus a real TLS/SQLite coordinator integration with two independent Linux worker identities, approval, execution, durable result recovery, pin refusal, cancellation and revocation. `test_linux_artifacts.py` covers input/result artifacts with the real coordinator and a simulated phone (tests/simworker.py, the real wire protocol, not Android) in both directions, unauthorized and mismatched downloads, interrupted transfers, symlinks and hardlinks. `test_linux_inference.py` adds the inference policy, a fake streaming llama.cpp server (chunked SSE, as llama-server sends it), cancellation, deadlines, output caps, restart without replay and revocation against the real coordinator. These tests run on the CI runner; they do not demonstrate physical multi-PC networking, automatic worker startup, real GPU inference or build jobs. Do not claim a production distributed AI fleet until the remaining integrations and hardware acceptance gates pass.
