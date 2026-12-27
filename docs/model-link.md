# Model Link: your phone uses this PC's models

Status: implemented and covered by simulated-phone tests (`fleet/tests/test_model_link.py` for the gateway, `fleet/tests/test_fleet_model_link.py` for fleet `inference.run`). **No phone app speaks this yet,
and nothing was run on a real phone, a real Victorious Mesh or real PC hardware.** The Arch edition has the Control Center **Linked devices** tab. The Debian edition gateway accepts Model Link named keys ([PR #233](https://github.com/Victorious93/VictorLinux/pull/233), `f1bd82b`), and Debian Tk has a **Linked devices** tab ([PR #234](https://github.com/Victorious93/VictorLinux/pull/234), `a1b1363`). None of this is physically verified.

Model Link lets a paired phone (DroidCommand-AI, VictorSuite, Victorious Browser) use the local models on a VictorLinux PC
as if they ran on the phone, much like LM Studio's LM Link, but over **your own** Victorious Mesh (Headscale) or your LAN,
with no account, no relay and no cloud.

It is **not a new protocol**. It is the existing optional OpenAI-compatible gateway (docs/remote-access.md) and the existing
*Pair phone* flow (docs/api-keys-and-pairing.md), plus per-device limits.

## How it is protected

| Need | How |
|---|---|
| End-to-end encryption | A linked device is accepted only over the gateway's HTTPS, whose certificate fingerprint the phone pinned from the pairing QR (`gfp`), or from a Victorious Mesh address (WireGuard, 100.64.0.0/10 or fd7a:115c:a1e0::/48), or over loopback (an explicit tunnel you run, such as `adb reverse`). Plain HTTP over a LAN is refused with `encryption_required`. |
| Authentication | The per-device key minted by *Pair phone* (single-use token, pinned TLS). Only its SHA-256 hash is stored. |
| No public exposure | Requests from a public internet address are refused for linked devices (`public_address`), even if the gateway was bound to one by mistake. No mDNS, no discovery, no relay. |
| Per-device revocation | Revoke deletes the key; the next request gets 401 (also after a restart). Pause blocks a device until you resume it. |
| Per-device model allowlist | `"*"` (all models) or a list of model file names. The model that answers must be on the list. |
| Per-device rate limit | Requests per minute per device (paired phones start at 60). Over the limit: 429 with `Retry-After: 60`. |
| Per-device concurrency | Optional `max_concurrent`: maximum simultaneous in-flight inference requests for that key. Omitted or cleared = unlimited. Over the limit: 429 `concurrency_limit` with `Retry-After: 1`. The slot is released when the request finishes, including upstream errors and client disconnects. A request that finds the limit reached waits up to 0.5 s for a slot before it is refused, because the previous request's slot is released just after its response is sent. |
| Per-device token budget | Optional `max_tokens_per_minute`: rolling 60-second token usage for that key. Counted from upstream `usage.total_tokens` when present, otherwise prompt+completion, otherwise a conservative estimate (or requested `max_tokens` when streaming). Omitted or cleared = unlimited. Exhausted budget: 429 `token_budget` with `Retry-After` until the window rolls. |
| Least access | Linked devices reach inference paths only. llama.cpp admin and introspection paths (`/props`, `/slots`, `/metrics`, `/tokenize`, the web UI) return 404, because they can reveal file paths. |
| Admin stays local | The Linked devices screen is part of the Control Center on 127.0.0.1 with its session token. Phones never see it. |

## Owner setup

1. Server & Access: turn on remote access, bind the gateway to this PC's **Mesh address** (`tailscale ip -4`, best) or LAN address, turn on HTTPS (`victor-tls-cert`). On Arch, **Bind to Mesh + HTTPS** does those three steps in one click when Mesh is connected and an API key already exists. The Control Center stays on `127.0.0.1`.
2. Server & Access, then *Pair phone*: scan the QR with the phone app.
3. **Linked devices** tab: the phone appears with all models allowed, "Mesh or LAN (HTTPS)" and 60 requests per minute. Concurrency and token budget start unset (unlimited). Choose *Edit* to narrow its models, set "Mesh only", change the request limit, or set/clear max simultaneous requests and tokens per minute. Empty concurrency or token fields mean no extra limit. *Pause*, *Resume* and *Revoke* are on the same row.

Phones paired before Model Link show as **not limited**. *Apply limits* turns them into linked devices; until then they keep their old, unrestricted key behaviour.

Policy is stored next to the key in `config/secrets.json` (`api_key_meta[hash].link`). Optional `max_concurrent` and `max_tokens_per_minute` live in that same object. Invalid values (zero, negative, boolean, non-integer) are rejected with HTTP 400. The gateway re-reads the file when it changes, so every change applies to the device's next request without a restart.

## Client contract (v1) for phone apps

Implement this in the phone app. Nothing here changes the phone repositories.

**Pairing** is unchanged: parse `victorpc://pair?v=1&id=…&n=…&gw=…&gfp=…&t=…&x=…`, connect to `gw` over TLS, compare the
server certificate's SHA-256 (DER) with `gfp` **before sending anything**, then:

```
POST {gw}/victor/pair   {"v":1,"t":"<token>","device":"Pixel 8"}
200 {"v":1,"ok":true,"api_key":"victor-…","key_id":"…","name":"Phone: Pixel 8"}
```

Store `api_key` in the Android Keystore. Send it as `Authorization: Bearer <api_key>` on every request, and keep pinning `gfp`
on every connection. If the PC is on Victorious Mesh, the app may use the PC's Mesh address instead of the LAN address in `gw`;
keep the same pin.

**Endpoints** (everything else is 404 `not_linked_path` for a linked device):

| Method and path | Purpose |
|---|---|
| `GET /victor/link` | This device's own policy and the running model (below). Call it after pairing and on app start. |
| `GET /v1/models` | OpenAI list: `victor-local` when the running model is allowed for this device, otherwise empty. `data[0].victor.file` is the model file name. |
| `POST /v1/chat/completions`, `/v1/completions`, `/v1/embeddings` | OpenAI-compatible, SSE streaming supported. Use model `victor-local` (or the file name from `/victor/link`). |
| `GET /api/version`, `/api/tags`, `POST /api/generate`, `/api/chat` | Ollama-compatible subset for Ollama-only clients. |
| `GET /victor/capabilities`, `/victor/companion` | Existing read-only reports (docs/companion-api.md). |
| `GET /victor/health` | No key needed. `503` while no model runs or the model is being switched. |

`GET /victor/link` response (schema 1):

```json
{"v": 1,
 "device": {"key_id": "3f9c0a1b2c4d", "name": "Phone: Pixel 8"},
 "policy": {"models": "*", "scope": "private", "rpm": 60, "paused": false},
 "loaded_model": {"name": "qwen2.5-7b-instruct-q4_k_m.gguf", "allowed": true, "id": "victor-local"},
 "transport": {"tls": true, "from": "mesh"},
 "usage": {"active": 0, "tokens_this_minute": 0},
 "endpoints": ["/api/chat", "..."]}
```

`policy.models` is `"*"` or a list of file names. `scope` is `private` (Mesh, LAN, or a local tunnel; never public) or `mesh` (Mesh only).
`transport.from` is `mesh`, `private` or `loopback`.
When the owner has set them, `policy.max_concurrent` and `policy.max_tokens_per_minute` are positive integers. When unset they are omitted, so a v1 client that only reads the original policy fields keeps working. `usage.active` is the number of inference requests currently in flight for this key. `usage.tokens_this_minute` is the rolling 60-second token count. Neither field contains keys, prompts or other devices.

**Errors** use the OpenAI shape `{"error": {"message", "type", "code"}}`:

| HTTP | `code` | What the app should say |
|---|---|---|
| 401 | (`authentication_error` type) | Key revoked or expired. Pair again. |
| 403 | `device_paused` | Paused on the PC. |
| 403 | `model_not_allowed` | The PC's running model is not allowed for this phone. |
| 409 | `model_not_loaded` | The asked-for model is allowed but not running. Phones cannot switch models. |
| 403 | `mesh_only` | Connect over Victorious Mesh. |
| 403 | `encryption_required` | Use the HTTPS address from pairing, or Victorious Mesh. |
| 403 | `public_address` | Never reachable from the public internet. |
| 404 | `not_linked_path` | Not part of Model Link. |
| 429 | `rate_limit_error` type | Over this phone's requests-per-minute limit; wait for `Retry-After`. |
| 429 | `concurrency_limit` | This phone already has `max_concurrent` inference requests in flight; wait for `Retry-After` (1 second) and retry. |
| 429 | `token_budget` | This phone's rolling tokens-per-minute budget is exhausted; wait for `Retry-After`. |
| 503 | `model_switching` / `server_unavailable` type | Retry later. |

The app must never ignore certificate errors, must never fall back to a cloud model on its own, and must say plainly when the PC refused.


`policy.fleet_device`, when present, is a fleet device id (`dev-` plus the id from `victor-fleet devices`). Revoking or unpairing that one fleet device also deletes this gateway key. Do not send the fleet device bearer to this gateway. [Certain]

The same inference paths are also accepted without the `/v1` prefix (`/chat/completions`, `/completions`, `/embeddings`, `/models`), matching the existing gateway. [Certain]

## Fleet jobs are a different credential

Chat uses the gateway key above. Fleet `inference.run` (the job from #133, [fleet/docs/LINUX_WORKER.md](../fleet/docs/LINUX_WORKER.md)) is assigned by the coordinator to a paired device and is not a phone chat API.

The owner may set a per-device policy. Until then the column is NULL and assignment is unchanged: a Linux worker started with `--model` still has standing consent, and plan approval still applies. [Certain]

When a policy is set, `inference.run` is assigned to that device only when:

- the device is still paired
- the stored JSON is readable (a corrupt value fails closed: `model link policy on this device is unreadable`)
- it is not paused (`model link paused on this device`; other operations such as `hash_files` are unchanged)
- `args.model_id` is on the allowlist (the policy is `*` or a list of aliases such as `victor-local`, never a path). Otherwise: `model not on this device's allowlist`
- fewer than `rpm` `inference.run` attempts for this device started in the last 60 seconds (`rpm` 0 means no limit). Otherwise: `model link rate limit`

The owner sets it on the private Unix socket, which the **Fleet devices** card on Linked devices calls. The CLI does not print the device bearer. [Certain]

```sh
victor-fleet model-link list
victor-fleet model-link set DEVICE_ID --models victor-local --rpm 30
victor-fleet model-link pause DEVICE_ID
victor-fleet model-link clear DEVICE_ID
```

A phone does not receive the PC's model by being the device assigned `inference.run`. The Linux worker on the PC runs that job against llama-server on `127.0.0.1`. Attributing such a job to the phone that asked is remaining work. [Certain]

## What is not done yet

See docs/FLEET_REMAINING_WORK.md (Model Link section): phone apps, one shared allowlist, attributing a PC-executed `inference.run` to the requesting phone, the Pi Linked devices tab, and a real phone on real Headscale. Per-device concurrency and token budgets on the Arch gateway key are merged ([PR #228](https://github.com/Victorious93/VictorLinux/pull/228)). Optional fleet-wide default-deny for `inference.run` is merged and stays off until the owner turns it on ([PR #230](https://github.com/Victorious93/VictorLinux/pull/230)). Debian gateway named keys are merged ([PR #233](https://github.com/Victorious93/VictorLinux/pull/233)). Debian Tk Linked devices is merged ([PR #234](https://github.com/Victorious93/VictorLinux/pull/234)). The Arch **Bind to Mesh + HTTPS** helper is in [PR #235](https://github.com/Victorious93/VictorLinux/pull/235) and is not a hardware result.

## Status labels

- [Certain] Gateway half implemented in `modellink.py`, `gateway.py`, `apikeys.py`, `cc_ext/link.py` and `web/ext/link.*`; tested by `fleet/tests/test_model_link.py` with simulated phones over real pinned TLS and a fake llama-server, including optional per-device concurrency and token budgets.
- [Certain] Fleet half implemented in `fleet/victorfleet/model_link.py` (scheduler, admin socket, `victor-fleet model-link`); tested by `fleet/tests/test_fleet_model_link.py` with simulated phones over real pinned TLS and SQLite. An unset policy does not change #133. Optional default-deny stays off until the owner enables it.
- [Certain] Debian gateway named keys and `GET /victor/link` landed in [PR #233](https://github.com/Victorious93/VictorLinux/pull/233). Debian Tk Linked devices landed in [PR #234](https://github.com/Victorious93/VictorLinux/pull/234). The Pi edition still has no Linked devices tab.
- [Certain] Not tested with any real phone app, real Victorious Mesh, real llama-server or real hardware.
- [Likely] Works unchanged over Victorious Mesh, because the gateway only sees a 100.64.0.0/10 client address there.
