# Architecture — VictorLinux

Map of the code **as it is** on `main` (`5037b21`, read 2026-12-12). Detailed behaviour lives in
`docs/` (one guide per feature) and `fleet/docs/`. Part of the
[Victorious Framework](https://victorious-framework.pages.dev) fleet.

## 1. Repository layout

```
profiledef.sh.jinja2, packages.x86_64.jinja2,   archiso profile templates for the Arch edition,
pacman.conf.jinja2, bootstrap_packages.x86_64   rendered per PLATFORM/TYPE by scripts/build.sh
airootfs/                                       files copied into the Arch image
  usr/local/bin/victor-*                        owner-facing commands (open, storage, model-import,
                                                mesh, phone, rustdeskv, bench, check, diag, ...)
  usr/local/lib/victorlinux/                    Python implementation behind them (below)
efiboot/, syslinux/                             UEFI and BIOS boot configuration
debian-edition/                                 Debian live build, installer preview, VM install tests
pi-edition/                                     Raspberry Pi arm64 image build
fleet/                                          fleet coordinator, workers and their tests (below)
scripts/                                        build, source pinning, sccache, USB writer, layout planner
tests/                                          pytest suites, browser (Node) UI checks, VM/boot helpers
voip/, tools/                                   VoIP pieces and helper tools
docs/                                           manuals, feature guides, test evidence, security audit
```

## 2. Workstation services (`airootfs/usr/local/lib/victorlinux/`)

| Area | Modules | Role |
|---|---|---|
| Control Center | `control_center.py`, `cc_ext/`, `victorcommon.py` | Local web UI and API on `127.0.0.1`; status dashboard, storage, models, chats. |
| Local inference | `gateway.py`, `apikeys.py`, `autotune.py`, `model_advisor.py`, `modellib.py`, `coral.py`, `imagegen.py`, `docchat.py`, `chatvault.py` | llama.cpp backend selection and tuning, optional authenticated OpenAI-compatible gateway with per-client keys, model library with SHA-256 checks, document chat, persistent chats. |
| Hardware and storage | `hostplan.py`, `pccheck.py`, `pcread.py`, `diskhealth.py`, `vbackup.py`, `safefs.py` | Hardware detection, drive planning by capacity, health and backups, safe filesystem helpers. |
| Privileged helpers | `victor-priv`, `victor-mesh-priv`, `victor-rustdeskv-priv`, `victordispatch.py` | Narrow root helpers called by the UI; symlink and path checks are covered by `tests/test_sec_*`. |
| Phone and input | `victorphone*.py`, `victorinput.py`, `victormic*.py`, `victorptt.py`, `qrsvg.py` | Phone mirroring (adb/scrcpy), phone-as-keyboard input service, phone microphone. |
| Network and remote | `victormesh.py`, `victorrustdeskv.py`, `hotspot.py` | Victorious Mesh (tailscale to the owner's Headscale), RustDeskV host/client, Wi-Fi hotspot. All off by default. |
| Security backend | `secbackend.py`, `secjobs.py`, `secprotocol.py`, `secset.py`, `secmsf.py` | Owner-scoped security tooling backend used by fleet apps. |
| Companion API | `companion.py` | API for fleet companion apps (`docs/companion-api.md`). |

## 3. Fleet (`fleet/victorfleet/`)

| Module | Role |
|---|---|
| `server.py`, `store.py`, `scheduler.py`, `protocol.py`, `tlsutil.py` | The single coordinator: TLS server, SQLite store, scheduler with leases and fencing, pairing, job DAGs, artifact protocol. |
| `client_api.py` | Scoped client proposal API (`fleet/docs/CLIENT_API.md`). |
| `linux_worker.py`, `local_inference.py` | Linux compute worker (read-only bounded ops) and a bounded client for the local llama-server. |
| `terminal.py`, `shell_verify.py` | Live terminal relay to paired phones through DroidCommand-AI and VictorSuite's broker; approval-gated shell verification. |
| `agent_gateway.py`, `dev_workspace.py`, `workflows.py` | Agent gateway (MCP), isolated development workspaces, workflow dispatch. |
| `node.py`, `boot_mesh.py`, `install_preflight.py`, `persistence.py`, `desktop.py` | Portable PC node, opt-in boot reconnect, installer preflight, persistence, desktop entry. |
| `messaging.py`, `micoffer.py`, `vos_resources.py` | Messaging handoff, microphone offers, VictoriousOS resource placement contract. |
| `cli.py` | `victor-fleet` CLI (`doctor`, `exec`, ...). |

Default paired-device quota is 4, shared by Android and Linux workers.

## 4. Trust boundaries

- The Control Center and admin API listen on loopback only. The optional gateway requires per-client
  keys and is off by default.
- Fleet pairing uses pinned certificates; a worker compares the coordinator fingerprint before sending
  anything. Revocation persists across restarts.
- Phone shell access goes DroidCommand-AI → VictorSuite broker, with on-device owner approval for each
  request; VictorLinux never holds an unrestricted Android shell.
- Privileged actions go through the `*-priv` helpers only; disk writes need an owner-chosen device.

## 5. Known gaps (from `docs/VICTORLINUX_REMAINING_WORK.md`)

No physical boot, GPU, multi-PC or installed-OS acceptance yet; the Debian installer is a preview;
duplicate device keys can enroll twice (owner decision pending); live inference and artifact handoff
for workers are first slices only.

---
_Victorious Framework · VictorLinux_
