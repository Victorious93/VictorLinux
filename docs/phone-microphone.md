# Phone microphone, PC detect and three-phone control (owner guide)

Work by Victorious. Status words below are literal: **Implemented**, **Built**, **JVM/host-tested**, **Emulator-tested**, **Physically verified**. Nothing here has been run on a physical phone.

## Choose a microphone
`victor-mic serve --offer NAME:ID:PROVIDER[:TTL][:read]` adds the phone read-aloud opt-in. `victor-mic list | status | use default | use pc <stable-id> | use phone <DEVICE> --provider droidcommand|keyboard | prefer-phone on --device D --provider P | virtual on [--set-default]`.
Settings live in `~/.config/victorlinux/mic.json` (0600) and are keyed by stable device identity and provider. A manual PC or phone choice is **never** replaced silently by a hot-plugged headset; only the explicit "use my preferred phone when no PC mic is available" fallback can substitute, and only with live, unexpired consent. A stored preference can never start capture: consent exists only in memory on the PC and expires (default 1 h, max 8 h) or on reboot.

## Pair a phone as a microphone
1. On the PC: `victor-mic serve --bind <LAN-or-VPN-address> --offer Nord:nord1:keyboard` (or `:droidcommand`). It prints one `vmic1;…` offer line (contains a one-time secret; show it only to the phone owner). Never bind a public address.
2. Phone: **Victorious Keyboard → PC microphone** (toolbar tile or Settings → Tools) or **DroidCommand-AI → My PC → Use this phone as microphone**. Paste the line, allow the microphone on that screen, start. A notification names the PC and has Stop and Mute.
3. Creating a new offer for the same handset releases the other app (explicit handover on one phone).
4. Optional: `--virtual-mic` publishes the phone as a user-session source `victor_phone_mic` for any Linux recorder (PulseAudio/pipewire-pulse). It is **not** made the system default unless you also pass `--set-default`; stopping removes it and restores the old default.
Stop/revoke: Stop on the phone, or end `serve`; expiry also ends it.

### Send the offer over fleet messaging instead of pasting it (DroidCommand-AI only)
If the phone is paired with the fleet coordinator (`victor-fleet pair`, worker mode on in DroidCommand):
`victor-mic serve --bind <LAN-or-VPN-address> --offer Nord:nord1:droidcommand --fleet-device <FLEET_DEVICE_ID>`.
The offer is **not printed**; it goes to the local coordinator, which queues it in memory for that one phone and delivers it over the phone's pinned, authenticated channel. In DroidCommand-AI, open **My PC -> Use this phone as microphone**: a card names the PC and offers **Use this offer** or **Dismiss**. Nothing is shared until you tap Use and allow the microphone; the app does not alert you by itself, so open it within the offer's lifetime (default 2 minutes, never more than 5 and never past the offer's own expiry). `victor-fleet mic-offer --device ID` does the same from a pipe (the line is read from **stdin**, never from arguments, which `ps` can show).
What stays out of storage: the offer secret is held in the coordinator's memory only (never in SQLite, its WAL, the events log, a log file or a backup; the event log records only that an offer was queued) and in the phone's memory only (never preferences or a database). A coordinator restart or a revoked phone discards pending offers on purpose. Messages on the reserved `victor.` topic prefix cannot be relayed by a phone, so a phone cannot forge an offer to its peer.
**Victorious Keyboard is not covered:** it is not a fleet worker (it has no enrolment with the coordinator), so the coordinator refuses `:keyboard` offers for fleet delivery. Keyboard offers are still pasted. A phone-local hand-off from DroidCommand to the Keyboard would add a new trust path between the two apps and is not built; it needs an owner decision.

## What is and is not covered
| Item | Implemented | Built | JVM/host-tested | Emulator | Physical |
|---|---|---|---|---|---|
| Mic settings/resolution, hot-plug rules, consent expiry, handover (Python) | yes | n/a | yes (25 tests) | – | – |
| VMIC1 stream: pinned TLS + HMAC bound to PC/phone/app, bounded buffer, replay drop | yes | n/a | yes, incl. Kotlin client ↔ real Python receiver | – | – |
| Virtual mic module handling | yes | n/a | with a fake `pactl` only | – | – |
| Voice grammar, echo guard, tile model, input routing/epochs, coordinate mapping | yes | n/a | yes | – | – |
| Detect PC / read-aloud policy (privacy filters) | yes | n/a | yes with a fake accessibility backend | – | – |
| AT-SPI backend | yes | n/a | yes against a REAL AT-SPI bus + GTK window under Xvfb (no window manager, not a full desktop); a bug was found and fixed this way | – | – |
| DroidCommand / Keyboard Android shells | yes | see handoff | – | – | – |
| `victor-pc detect` / `victor-pc read --enable [--speak]` | yes | n/a | CLI gating tested; AT-SPI read **not run** | – | – |
| scrcpy tile placement (`scrcpy_tile_argvs`): one window per phone via --serial, view-only unless granted | yes | n/a | argv tested only | – | – |
| Tk mic settings window `victormicgui.py` | written, py_compile only (no Tk here) | – | no | – | – |
| Web (Arch) card + `/api/mic` tested; Debian Tk tab and `victormicgui` window written, syntax-checked only | yes | n/a | API tested; Tk **not rendered** | – | – |
| Dispatcher `victordispatch` (voice and manual share one gate; fixed adb key argv per named serial) | yes | n/a | yes | – | – |
| Microphone… button in the Phone GUI | written, syntax-checked only | – | no (no Tk) | – | – |
| Push-to-talk pipeline `victorptt` (focus bound at press, echo guard, cancel on disconnect, 15 s cap) + `serve --ptt` | yes | n/a | yes with a fake recogniser; Vosk backend **not run** (no model) | – | – |
| Read PC screen aloud from the phone: `:read` opt-in on the offer, PC replies over the same session; Kotlin client + DroidCommand button speaking via local TTS | yes | DroidCommand compiles | Python and Kotlin round-trip against the real receiver; AT-SPI and phone TTS **not run** | – | – |
| Phone GUI push-to-talk button + F9 hold, source = selected mic (PC via `parec`, phone via `serve --ptt-socket`), model-missing help | yes | n/a | yes (controller, socket, capture, key-repeat); Tk button rendered under Xvfb | – | – |
| Phone dashboard 1-3 tiles in one window (`victordash`, details in `docs/phone-dashboard.md`) | yes | n/a | core + Tk under Xvfb with a **fake adb**; real phone **not** run | – | – |
| Embedding scrcpy in the Tk window | **not possible** (scrcpy has no embed option); in-window preview is `screencap` ~1-2 fps, scrcpy windows are placed beside it | – | – | – | – |
| (still missing:) rustdeskV phone-to-phone, read-aloud on the phone | see later sections | – | – | – | – |

See the handoff message for the shortest remaining checks.
