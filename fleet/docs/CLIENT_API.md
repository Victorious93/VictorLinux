# Scoped fleet proposal client API (v1)
Status: implementation under review; no Android client integration or physical-device verification yet.

VictorBots and DroidCommand planning clients can submit proposals to the existing coordinator, not its local admin API. Device and proposal client credentials are separate. The listener remains loopback by default; existing explicit LAN/VPN configuration applies. Clients MUST validate TLS with the owner-confirmed coordinator certificate/SPKI pin before transmitting credentials. Never disable verification in production.

## Owner setup
Run on the coordinator as its local owner:
```sh
victor-fleet clients create victorbots project-a --op hash_files
victor-fleet clients list
victor-fleet clients revoke CLIENT_ID
```
Creation shows a bearer credential once; save it in a client secret vault, not in a model context, Git, logs or command-line arguments. Revocation blocks new calls and atomically withdraws still-proposed plans. Already approved plans remain under owner control. Credential hashes, project, allowed operations and submission mappings persist in the existing database. No clients exist by default. A project identifier is a namespace for proposal access, NOT a filesystem grant or project membership service.

## HTTPS API
All endpoints require the separate client credential in Authorization: Bearer <credential>.
- POST /v1/client/plans: JSON with exactly project, request_id and spec. spec has title (optional) and jobs (1–16). Each job accepts key, op, args, deps, inputs and deadline_s (optional, 1–86400 seconds). Existing DAG validation applies. No coordinator-local jobs, root requests, auto-approval, priority override, device pins or client-specified retry policies.
- GET /v1/client/plans/<plan>: own plan only; returns project, request_id, title, state and job IDs, operation, state and attempts. No other clients' plans, results, file contents or artifacts.
- POST /v1/client/plans/<plan>/withdraw: withdraw a still-proposed plan; empty body or {}. Approved plans must be cancelled through the local owner interface.

Example proposal (demonstrates the transport only; hash_files needs an authorized input artifact, which this API cannot yet stage):
```json
{"project":"project-a","request_id":"request-001","spec":{"title":"Review hash workflow","jobs":[{"key":"hash","op":"hash_files","args":{"algorithm":"sha256"}}]}}
```

Identical retries with the same request ID return the same plan, including across restart. Different contents with a reused ID return HTTP 409 (request_conflict). Keep the request ID before sending; after a timeout retry the identical request rather than creating a new ID. HTTP 401 means invalid credential/project, 404 means no accessible plan or route, 400 means invalid/disallowed operation or withdrawal, 413 means size/quota exceeded. Body cap 128 KiB, 4 pending proposals per client, 32 active credentials, existing global plan limit. There is no arbitrary admin API proxy.

## Owner review
```sh
victor-fleet review PLAN_ID
victor-fleet approve PLAN_ID
victor-fleet cancel PLAN_ID
```
The local review response includes the submitting client/project and full normalized proposal (including arguments). Inspect them before approving. All client plans require approval even if the owner disabled general plan approval. Phone-side execution checks still apply; approval on the coordinator grants no additional device capability. Existing GUI review does not yet display all client metadata; use the CLI for full review.

## Fleet inference default-deny
Fleet `inference.run` stays permissive for a paired device whose `model_link_json` is unset (`NULL` or empty). That is the default, so existing workers keep working. Corrupt policy JSON still fails closed. Linux worker `--require-inference-approval` is a local gate on that worker; it is not this coordinator setting.

The owner can turn on a fleet-wide default-deny. While it is on, `inference.run` is not assigned to a device that has no explicit model-link policy. A device with a valid non-paused policy that allows the requested model alias is still eligible. Other operations such as `hash_files` are unchanged. The live switch is stored in SQLite and survives restart.

```sh
victor-fleet model-link default-deny status
victor-fleet model-link default-deny on
victor-fleet model-link default-deny off
victor-fleet serve --default-deny-inference
victor-fleet config --default-deny-inference on
```
`serve --default-deny-inference` and `config --default-deny-inference on` enable the setting at coordinator start (`config` needs a restart). `victor-fleet model-link default-deny on|off` applies immediately through the local admin socket. Per-device allowlists stay on `victor-fleet model-link set`.

## Tests and limitations
```sh
python3 -m unittest discover -s fleet/tests -p 'test_client_api.py' -v
python3 -m unittest discover -s fleet/tests -p 'test_scoped_proposal_e2e.py' -v
```
The client API tests exercise actual TLS and SQLite, including concurrent retry and restart, not a physical phone. `test_scoped_proposal_e2e.py` adds the owner-approval path: a scoped token submits `linux.hash_text`, the job stays unexecuted until the owner approves, a real Linux `Worker` then returns the verified SHA-256, the token is refused on worker/admin HTTPS paths, and an owner decline never runs the job. Temporary directories and an in-memory hash string are synthetic. This is not VictorBots, DroidCommand-AI, or a physical device. This API still does not implement the Android-side adapter, credential import UI, artifact staging, full result retrieval, scoped cancellation after approval, rate limiting beyond proposal quotas, or a shared project knowledge store. Do not expose this service directly to the public internet. Owner-defined safe workflows and project-scoped file grants must precede wider operation access.
