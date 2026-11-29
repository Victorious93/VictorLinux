# Phone dashboard and push-to-talk (owner guide)

Work by Victorious. Status words are literal. See `docs/phone-microphone.md` for the microphone side.

## Start it
`victor-phone-dashboard` (menu entry "VictorLinux Phones (dashboard)"), or **Dashboard…** in the single-phone window `victor-phone-gui`. Add `--low-load` on an older/8 GB PC (preview every 2 s instead of every 0.7 s). `victor-phone-gui` and `victor-phone-headless` are unchanged.

## What you see
One dark window, one, two or three phones. Each tile shows the **nickname**, **VIEW/CONTROL**, **LIVE/RECONNECTING/DISCONNECTED**, a star on the **focused** phone and INPUT on the phone that currently holds your keyboard and mouse. Wide window: the focused phone is enlarged when three are shown. Narrow window: the tiles stack. A fourth phone asks **which tile to replace**; nothing changes until you choose.

### Honest limits of the picture
* scrcpy **cannot be embedded** in a Tk window (it has no parent-window option and opens its own SDL window). Reparenting that window with X11 calls would be X11-only and fragile, so it was not attempted.
* The in-window picture is `adb exec-out screencap -p` per phone: **about 1-2 frames per second, no audio**. It is meant for watching and for clicking, not for video.
* **Live (scrcpy)** starts one real-time scrcpy window per phone, placed beside the dashboard (`victorscreens.scrcpy_tile_argvs`), view-only unless you hold input.

## Control, step by step (nothing is on by default)
1. **Allow control** on a tile (phones start view-only). **Revoke control** undoes it at any time and discards queued input for that phone.
2. **Take input** on one phone. Only one phone holds input; click, drag, mouse wheel, Back/Home/Recents and typing then go to that phone only. Typing is limited to letters, digits and `. , - _ @` and space (the phone's shell parses `input text`).
3. **Release input** button or **Ctrl+Shift+R** (also cancels a running push-to-talk). **Disconnect** stops that phone's stream.
A reconnect changes only that phone: its input epoch advances, queued clicks for it are dropped and input must be taken again. The other streams keep running.

## Push-to-talk
Hold **Hold to talk** or **F9** (a keyboard auto-repeat is collapsed into one press and one release). The microphone is opened **only while you hold** and closed on release. The source is the one chosen in Settings > Audio > Microphone: a PC microphone (captured with `parec`) or the paired phone (`victor-mic serve --ptt-socket`; audio stays in that process, only the transcript comes back over an owner-only Unix socket). The command is **bound to the focused phone at the moment you press**; naming a phone ("Pixel home") overrides that; if focus moved while you spoke and you named nobody, it asks instead of guessing. Back/Home/Recents obey the same gate as the buttons (phone must be CONTROL and hold input). If the chosen microphone changes or drops mid-sentence the utterance is discarded.

### Speech model (offline, not bundled, nothing is downloaded for you)
When none is installed the button explains it, and buttons keep working. Steps (also `victor-ptt model-help`):
1. `pip install vosk`
2. Download a model from the Vosk project's page <https://alphacephei.com/vosk/models>, e.g. `vosk-model-small-en-us-0.15.zip` (about 40 MB).
3. `mkdir -p ~/.local/share/victorlinux/stt && unzip vosk-model-small-en-us-0.15.zip -d ~/.local/share/victorlinux/stt`
(`victor-model-import` is for GGUF language models only.) `victor-ptt status` reports microphone and model readiness.

## Privacy
Frames, audio and transcripts stay in memory. Nothing from a screen or microphone is written to logs, job queues or backups. Nicknames only are stored (`~/.config/victorlinux/phone-nicknames.json`, 0600).

## Status
| Item | Implemented | Host-tested | Rendered (Xvfb) | Emulator | Physical |
|---|---|---|---|---|---|
| Dashboard core (permissions, epochs, reconnect isolation, 4th phone, input gate, text safety) | yes | yes (core tests) | – | – | – |
| Tk window, wrapping toolbar, tile chrome, pointer->device mapping, GUI->adb argv | yes | yes, against a FAKE adb that serves PNGs | yes, screenshots at 1000 px and 420 px | – | **no** |
| Preview from a real phone (`screencap`), real input via adb | yes | **no** | – | – | **no** |
| PTT controller, socket server/client, key-repeat handling | yes | yes (fake recogniser, real Unix socket, real subprocess capture) | button path to the model-help dialog | – | – |
| Vosk recognition with a real model | yes | see the handoff for the result | – | – | **no** |

## Keep adb and admin interfaces off the public internet
Run `victor-exposure`: it lists adb (5555, 5037), VictorInput admin (8472), the security backend (18099), RustDesk direct/console ports and other admin UIs that listen on a wildcard or public address (exit 1 if any is [BAD]). Host-tested with sample `ss` output and against real sockets (a wildcard `5555` was flagged, the loopback adb server was not). It reads only this machine's sockets: it cannot see a router port-forward or a firewall, so confirm those separately. Remote phone control over the internet should go through a VPN (WireGuard/Tailscale/Headscale), never a forwarded adb port; see `rustdeskV/docs/victor/REMOTE_CONTROL.md`.

## Cost of three streams (measured 2026-11-22, `tools/bench_streams.py`)
Host: 4 CPUs, 16 GB, Python 3.12, 20 s runs, **synthetic sources**. CPU is percent of ONE core. The dashboard numbers use a **fake adb** that returns a 1080x2400 PNG, so they exclude real adb/USB cost; **scrcpy windows (Live) were not measured** (no phone). Real phone screenshots are usually 1-3 MB, between the two PNG rows below.
| Test | CPU (one core) | Peak memory |
|---|---|---|
| 3 real-time phone microphones into `victor-mic serve` (TLS, 997 frames each) | 2.0 % | 22 MB |
| Dashboard, 3 tiles, normal profile (0.7 s), smooth 40 KB PNG | 28.6 % | 56 MB |
| Dashboard, 3 tiles, normal profile, **worst case** noisy 7.8 MB PNG | 88.7 % | 160 MB |
| Dashboard, 3 tiles, **low-load profile (2.0 s)**, worst-case PNG | 30.8 % | 160 MB |
**8 GB / older PC:** memory is not the constraint (under 200 MB). CPU is: start with `victor-phone-dashboard --low-load` (about a third of the worst-case load), keep Live (scrcpy) to one phone, and turn mirroring audio off. Tk decoding of large PNGs is the cost, so a slower CPU will scale these CPU figures up. The low-load profile has not been run on an actual 8 GB machine.
