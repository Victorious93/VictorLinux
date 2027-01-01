# Access defaults

* No shared password: user `victor` is created locked in the image (live-config's default `live` password and `NOPASSWD: ALL` sudoers are bypassed by pre-creating the user and booting with `noroot`; hook `9999` fails the build if either appears).
* AI apps run as `victor`. The first owner password is set by the root-only console service. A locked account cannot set its password through `victor-priv`. Once set, changing or resetting the password requires the current password. The narrow helpers in sudoers cover operations such as mounting VICTORDATA, temporary sessions, the firewall, and SSH.
* SSH: disabled; enable only from Control Center with your **public key**; key-only, `AllowUsers victor`, no root, bound to the address you pick. Host keys are generated at that moment (unique per drive/boot).
* Firewall: nftables default-drop inbound (loopback, established, ICMP, DHCP allowed). A separate `inet victor_netproof` table only counts destinations (policy accept); it does not open ports. See `docs/offline-proof.md`.
* No keys/passwords in logs or diagnostics; the ISO contains no machine-id, SSH host keys, API keys or certificates (verified by `scripts/verify-iso.sh`).
* Data-drive credentials (F-10): `owner.shadow` and the saved SSH keys on VICTORDATA/TORIDATA are applied at boot only when sealed by this machine (HMAC with a root-only key, bound to the drive UUID). An unapproved drive is plain storage. Approval is at the physical console (`victor-owner-setup`, root only, not in sudoers): type the password the drive claims to hold. Details: `docs/SECURITY_AUDIT.md`.
* Revocation: Control Center → Remote access → *Revoke ALL* (SSH off, keys removed, firewall closed), *Rotate key* (API), `reset-owner` (needs current password).
* Known limitation: any process already running as `victor` can use `victor-priv`'s non-destructive verbs (e.g. mount VICTORDATA, open the firewall port for a configured address). That is the intended single-owner trust model; it cannot set/reset the password or reach other root functionality.

# Security switches (kernel hardening, Wi-Fi MAC privacy, AppArmor, automatic security updates)

All four are **on by default** (automatic updates only on an installed PC). Control Center → **Security** tab, or a terminal:

```sh
victor-security status            # add --json for scripts
victor-security off kernel        # asks for the owner password when one is set
victor-security on kernel
```

| Switch | What it does | Off means |
|---|---|---|
| `kernel` | `/etc/sysctl.d/60-victor-hardening.conf`: hides kernel addresses and kernel logs from programs, `ptrace_scope=1` (debugging your own programs still works; attaching to an unrelated process needs sudo), no kexec or unprivileged BPF, protected FIFOs/regular files, no ICMP redirects or source routing, SYN cookies. Reverse-path filtering is **loose** so Tailscale keeps routing. Not changed: IP forwarding, user namespaces (browsers, containers), perf, memory overcommit. | The file is renamed to `.off`. Some settings (kexec, BPF) can only be relaxed by a restart, so it is fully off after the next restart. |
| `wifi-mac` | `/etc/NetworkManager/conf.d/60-victor-mac-privacy.conf`: each Wi-Fi network sees its own stable made-up address for this PC. Wired networks keep the real address (Wake-on-LAN and wired reservations unchanged). | Renamed to `.off`; Wi-Fi uses the real address from the next connection. A router reservation for this PC's Wi-Fi needs to be made again after turning it on. On a temporary (live) session the made-up address changes every boot. |
| `apparmor` | Debian's `apparmor` package with the profiles Debian packages ship themselves (no extra profile packs). | `systemctl disable apparmor` and `aa-teardown`: profiles are unloaded now and not loaded at boot. |
| `auto-updates` | Installed PCs only. `unattended-upgrades` installs **Debian security fixes only** once a day (`/etc/apt/apt.conf.d/51victor-unattended-upgrades` clears Debian's default list, which also takes point releases) and never restarts the PC. The installer preview turns it on; `victor-installed-verify` checks it. A temporary session is never updated: its apt timers stay masked. | `/etc/apt/apt.conf.d/52victor-auto-upgrades` is rewritten with `"0"`; nothing installs by itself. VictorLinux's own packages are never installed by this. |

How it is enforced [Certain, `debian-edition/tests/test_security.py`]: the switches are changed only by
`victor-security-priv`, a root helper with fixed verbs (`set kernel|wifi-mac|apparmor|auto-updates on|off`) allowed in sudoers by exact
path. Turning a protection **off** checks the owner's current password (same check as a password change); turning one
**on** never asks. An owner with no password yet (a fresh temporary session) can switch freely. Config-file switches are
renamed, never edited, so turning one back on restores exactly what VictorLinux shipped. On a temporary session a change
lasts until power-off; on an installed PC it stays.

Not yet tested [Likely]: games, local AI and containers with AppArmor on in a running desktop, and the Wi-Fi address on
real Wi-Fi hardware. CI only builds and boots the image in a VM. The firewall (nftables, inbound blocked) is unchanged
and not a switch here.

# Virus scan (ClamAV, on demand)

Control Center → **Security** tab → **Virus scan (ClamAV)** card, or a terminal:

```sh
victor-security virus-status          # engine version and virus definition date
victor-security virus-update          # download new definitions from ClamAV's servers (about 300 MB the first time)
victor-security virus-scan            # scan your home folder; or give a folder or file: victor-security virus-scan /media/usb
```

* **Nothing runs by itself.** The `clamav-freshclam` updater and its one-shot boot updater and timer
  (`clamav-freshclam-once`) ship disabled and masked (hook `0200`), there is no
  `clamav-daemon` and no on-access scanning. The PC contacts ClamAV's update servers only when you press
  **Update virus definitions** (`victor-security-priv virus-update`, a fixed verb with no arguments that runs
  `freshclam`; it needs no password because it only adds protection). On a temporary session the definitions last
  until power-off.
* **A scan only reads.** `clamscan` runs as you (never as root), so it reads only what you can read, and it is never
  given `--remove`, `--move` or `--copy`. Flagged files are listed with the name of what ClamAV matched; deciding what to
  do with them is yours. `/proc`, `/sys`, `/dev` and `/run` are skipped.
* A scan stops after 6 hours, an update after 30 minutes. At most 500 flagged files are listed (the count is exact).
* **Not every file is checked.** ClamAV passes over very large files (its default limit is about 100 MB). A large
  file on its own is listed as "too large to check"; one packed inside an archive is passed over silently, so every
  report says so. Files you cannot read are counted. `virus-scan` exits 0 only when nothing was found and nothing was
  listed as unchecked, and 3 otherwise.

How it is enforced [Certain, `debian-edition/tests/test_clamav.py`, 23 host tests with a fake ClamAV]: fixed scan
arguments, refused paths (relative, missing, symbolic links, `/proc` and the like), parsing of clean, flagged and error
output, the root helper accepting only `virus-update`, the packages present without the daemon, and the updater off at
boot. CI boots the built image and runs
`clamscan` there with a test signature (`tests/clam_probe.py`), so the arguments and output reading are checked
against the ClamAV that ships. Not yet tested [Likely]: a real `freshclam` download, a scan with real definitions,
and real hardware.

