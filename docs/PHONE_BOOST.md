# Phone Boost: a paired phone as an extra model for this PC

Status: v1 implemented in the Arch Control Center (**Phone Boost** tab) and covered by simulated-phone tests
(`tests/test_phone_boost.py`, plus a Phone Boost check in `tests/browser_ui.js`). **No phone app offers a model
server for this yet, and nothing was run on a real phone, a real Victorious Mesh or real PC hardware. Any speed
benefit from a phone is unmeasured.** The Debian and Pi editions do not have this tab.

Phone Boost is the reverse of [Model Link](model-link.md). Model Link lets a phone use this PC's models. Phone Boost
lets a paired phone that runs a small local model (a llama.cpp server on the phone) answer prompts from this PC,
for **one chosen model**.

## What v1 does

* Lists phones paired with the fleet coordinator (Fleet tab). Pairing or plugging in a phone only lists it.
* For each phone, the owner enters the address of the phone's model server, the SHA-256 certificate pin when it
  uses HTTPS, an optional API key, and the one model it offers. Then the owner opts that phone in.
* The owner turns Phone Boost on (off by default) and selects one opted-in phone.
* **Send a prompt to the selected phone** sends one chat completion to that phone and shows the answer.

This PC's local model stays primary. The main chat and the local llama-server are not changed and never route to a
phone. The phone answers only prompts sent from the Phone Boost page.

## Rules

| Rule | How |
|---|---|
| Off by default | `config/phone-boost.json` starts absent, which reads as off. Turning Phone Boost off clears the selection. |
| Per-phone opt-in | A phone can be selected only after its own opt-in, and only while it is paired. Opting out or removing it clears the selection. |
| Pairing-based | Only devices the fleet coordinator reports as `paired` can be set up or used. A revoked phone is refused with `not_paired`. |
| Pinned keys | HTTPS connects with the phone certificate's SHA-256 checked before any request byte is sent. A mismatch sends nothing. |
| Mesh or pinned HTTPS on the LAN | Plain HTTP is allowed only to a Victorious Mesh address (100.64.0.0/10, fd7a:115c:a1e0::/48) or a loopback tunnel such as `adb reverse`. LAN addresses need HTTPS with a pin. |
| Never public internet | Public addresses are refused. Only numeric IP addresses are accepted, so no DNS lookup is made. Redirects are never followed, and environment proxies are not used. |
| No cloud, no telemetry, no downloads | Nothing is relayed, reported or downloaded. |
| Clear failure | When the phone is unreachable, refuses the key, or answers badly, the page says so and states that nothing was sent anywhere else. There is no fallback to any other endpoint. |
| Secrets | The phone API key is stored in `config/phone-boost.json` (mode 0600) and is never returned by the API or shown again. |
| Admin stays local | The tab is part of the Control Center on 127.0.0.1 with its session token. |

## Phone side (not built)

The phone must run an OpenAI-compatible server (for example llama.cpp `llama-server`) that answers
`GET /v1/models` and `POST /v1/chat/completions`, reachable from the PC over Victorious Mesh, pinned HTTPS on the
LAN, or a local tunnel. No fleet phone app does this today.

## API (Control Center, owner only)

`GET /api/phone-boost` (add `?check=1` to probe opted-in phones), `POST /api/phone-boost/enable`,
`/device`, `/select`, `/remove`, `/check`, `/ask`.
