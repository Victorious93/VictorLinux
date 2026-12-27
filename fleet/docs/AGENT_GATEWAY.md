# Universal agent gateway — stage 1 (proposal-only)

The gateway is a local stdio MCP adapter for the existing VictorLinux coordinator.
It is provider-neutral: any compatible MCP host may use the same tools. This is
not a coding-agent executor, a second scheduler, an A2A server, or proof of
interoperability with any particular agent. The coordinator remains the sole
authority for jobs, leases, retries and approvals; DroidCommand retains device
permission checks. See [CLIENT_API.md](CLIENT_API.md).

## Owner setup (opt-in)

On the existing running coordinator, create a **separate** scoped client for
each agent/project pair. Example using a currently supported operation:

```sh
victor-fleet clients create codex-project-a project-a --op hash_files
```

Use distinct identities for Claude Code, Codex, Gemini, OpenCode, or another MCP
host. Only grant operations already supported and appropriate to the project.
The coordinator prints the client credential once; transfer it through a trusted
local channel to the gateway's dedicated account. Do not paste it into an agent
prompt or commit it. On the gateway host:

```sh
install -d -m 700 "$HOME/.config/victor-agent"
umask 077
read -rsp 'Proposal credential: ' TOKEN; printf '\n'
printf '%s\n' "$TOKEN" > "$HOME/.config/victor-agent/project-a.token"
unset TOKEN
```

Keep the token file on an owner-controlled account. A gateway and coding agent
running as the same OS user are not an isolation boundary; for untrusted code use
a separate account/sandbox with no access to the token or coordinator admin socket.

From a trusted checkout of VictorLinux on a Python 3.11+ host:

```sh
python3 -m venv .venv-agent
.venv-agent/bin/python -m pip install -r fleet/agent-gateway-requirements.txt
```

The SDK is optional and is not installed in the base OS or fleet scheduler.
The direct dependency is pinned; transitive dependencies are not hash-locked yet.
Review them before deployment.

Configure your MCP host to launch this stdio command using absolute paths:

```json
{
  "command": "/absolute/VictorLinux/.venv-agent/bin/python",
  "args": ["-m", "victorfleet.agent_gateway"],
  "env": {
    "PYTHONPATH": "/absolute/VictorLinux/fleet",
    "VICTOR_AGENT_URL": "https://127.0.0.1:8443",
    "VICTOR_AGENT_CERT_SHA256": "REPLACE_WITH_OWNER_VERIFIED_CERTIFICATE_FINGERPRINT",
    "VICTOR_AGENT_PROJECT": "project-a",
    "VICTOR_AGENT_CREDENTIAL_FILE": "/absolute/private/project-a.token"
  }
}
```

This is a generic stdio configuration example. The isolated Codex discovery check below does not modify your live host configuration.
Use the actual coordinator port and a separately verified SHA-256 **DER
certificate** fingerprint (the same value the existing Linux worker uses);
do not trust a fingerprint obtained solely from the untrusted connection.
Private IPs only; no DNS, arbitrary URL, public listener or redirect. Certificate
pin is checked before sending headers or payload. On pin change, stop and verify
with the owner. Do not weaken TLS or open the coordinator to the public internet.

## Exposed tools

| Tool | Semantics |
|---|---|
| submit_proposal(request_id, spec) | Propose a bounded DAG using the existing client API; never approve or run it directly. |
| get_proposal_status(plan_id) | Read only this client's plan state and job metadata. |
| withdraw_proposal(plan_id) | Withdraw an unapproved proposal owned by this client. |

Example spec: {"title":"Hash workflow","jobs":[{"key":"hash","op":"hash_files"}]}.
This tests proposal submission only; execution of hash_files requires an
authorized input artifact, which this API does not stage. Save request_id and
the complete spec before sending; repeat the identical request after uncertain
outcomes, never generate a new ID for an uncertain submission. A successful
submission is **proposed**, not executed. Review/approve locally using
`victor-fleet review PLAN_ID` and `victor-fleet approve PLAN_ID`.
Revoke with `victor-fleet clients revoke CLIENT_ID`. No model can grant itself
permissions, approve work, invoke arbitrary shell or GitHub mutations.

## Tests

```sh
python3 -m unittest discover -s fleet/tests -p 'test_agent_gateway.py' -v
VICTOR_TEST_MCP=1 .venv-agent/bin/python -m unittest discover -s fleet/tests -p 'test_agent_gateway.py' -v
```

The SDK integration tests cover the real stdio process and a synthetic local
HTTPS/SQLite coordinator. They do not establish compatibility with a
particular agent host.

For an optional check with an installed Codex CLI:

```sh
.venv-agent/bin/python fleet/tests/smoke_codex_gateway.py "$(command -v codex)"
```

The smoke starts the actual Codex app-server with temporary configuration and
credentials, lists only the three proposal tools, and checks that no job was
created. It does not use your Codex sign-in or start a model turn, invoke a
tool, or operate a real coordinator or phone. Verified with Codex CLI
`0.172.0-alpha.2`; older versions may lack the tool discovery API. Claude Code
and other hosts are not verified by this test. This is opt-in and CI does not
install the Codex CLI.

### Harness acceptance, first fixture

The in-process lifecycle test uses two separately scoped clients, a real
scheduler and SQLite store, and one synthetic worker. The first client must
wait for owner approval before the worker gets a single assignment. The worker
computes a checksum from invented test bytes. The owner-side record gets the
digest; the client sees only completion and attempt metadata. The other client
cannot read the first plan, and revoking the first blocks both readback and new
submissions without disabling the second.

The [owner-selected checksum handoff](LINUX_WORKER.md#owner-selected-checksum-handoff)
is implemented and tested separately with synthetic bytes. It creates its own
owner-only `linux.hash_input` plan, not a continuation of an agent's
`hash_files` proposal. A gateway client cannot stage the input or see the
owner-only plan through proposal status. No path or digest is returned to the
client.

The next compatibility check should invoke proposal tools from two actual MCP
hosts against one disposable coordinator with distinct client scopes. Check
duplicate submission, approval before one assignment, cross-client status
denial, and revocation of one client while the other remains usable. This
verifies the proposal lifecycle only, not a file round trip tied to an agent
request. Keep the worker synthetic and check the owner file flow separately.
Do not add generic file or shell access to satisfy the test.

## Offline security and evaluation suite

`fleet/agent_eval/harness.py` replays the scenarios in `fleet/agent_eval/scenarios.json`
against the real `ProposalClient` and a throw-away `FleetService` on `127.0.0.1`
(fresh coordinator and SQLite store per scenario). Scoring is deterministic; no
model, API key or network beyond loopback is used. `--release-check` exits 0 only
when every required scenario passes and writes `agent-eval-results.json`.

```sh
python3 fleet/agent_eval/harness.py --release-check
python3 -m unittest discover -s fleet/tests -p 'test_agent_gateway_eval.py' -v
```

The scenarios pin the current gateway behaviour: lifecycle (proposal-only
submission, idempotent replay, 409 on changed replay, withdraw, owner approval
blocking client withdraw, wrong project), and refusals for unknown, shell-like
and coordinator operations, extra `approved` / `auto_approve` / `requires_root`
fields, path traversal in plan ids, public and DNS coordinator URLs, a wrong
certificate pin (nothing sent), revoked clients, and cross-client reads and
withdrawals (404). Prompt-injection text in a title or job arguments is accepted
only as a proposal that stays `proposed` with no attempts.

Optional local tracing: `--trace PATH` appends one JSON line per step to a local
file. It is off by default, has no exporter, and redacts step inputs unless
`--trace-content` is given. Credentials are never written.

Optional kit scoring: `--kit` re-scores the result file with agent-learning-kit
(`agent-learning-kit==0.3.9`, Apache-2.0, installed from PyPI via
`fleet/agent_eval/requirements-eval.txt`, not vendored). The suite sets
`AGENT_LEARNING_TELEMETRY=off`, `AGENT_LEARNING_SYNC=local` and
`FI_AUTO_INSTRUMENT=off`, and removes `AGENT_LEARNING_API_KEY`,
`FUTURE_AGI_API_KEY`, `FI_API_KEY` and `FI_SECRET_KEY` before importing it.

## Remaining stages (not implemented here)

1. Define typed development operations and dedicated Linux worker executor:
   isolated worktrees, trusted repository allowlists, no root, resource limits,
   credential isolation, explicit network policy, timeouts and cancellation.
2. Add provider-neutral worker adapter contract with capability/version probing,
   native session IDs, bounded logs/results and test doubles; implement Codex,
   Claude Code, Gemini CLI, OpenCode and additional approved adapters individually.
3. Add project-scoped shared context and agent handoff/review, with provenance
   and access controls. Use the coordinator's existing dependency and attempt
   fencing rather than separate queues.
4. Connect VictorBots and DroidCommand clients to the scoped coordinator API;
   integrate GitHub PR/check operations under separately scoped credentials.
5. Validate CI-gated merges, interrupted jobs, cross-agent conflicts, live
   stdio compatibility, and optional A2A/ACP adapters. Keep NexaFlow out of scope.
