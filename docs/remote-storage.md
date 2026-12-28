# Optional remote storage (Arch edition)

Remote storage lets you attach a network share or a cloud storage account **you choose** as an extra place for files.
It is **off by default**, optional, and never required: boot, local AI and local drives work with no remote configured,
no remote reachable, or the helper tools missing.

| Protocol | Tool (packaged in the image) | Typical use |
|---|---|---|
| SMB/CIFS | `cifs-utils` (`mount.cifs`, mounted by the privileged helper) | Windows shares, most NAS boxes |
| NFS | `nfs-utils` (`mount.nfs`, mounted by the privileged helper) | Linux NAS / servers |
| SSHFS (SFTP) | `sshfs` (FUSE, runs as the desktop user) | Another Linux machine; SSH key recommended |
| WebDAV | `rclone` (FUSE, runs as the desktop user) | Nextcloud-style servers you run |
| Cloud providers | `rclone` (S3-compatible, B2, Drive, Dropbox, OneDrive and others rclone supports) | A cloud account you choose |

`rclone`, `sshfs`, `cifs-utils` and `fuse3` are in `packages.x86_64.jinja2`. Nothing is downloaded at runtime; if a tool
is missing, that protocol shows **unavailable** and everything else keeps working.

## Rules

- **Opt-in.** Nothing is contacted until you turn remote storage on, save a remote and press **Connect** (after confirming the address).
- **Files only.** Remote storage is never used for AI inference or as a model fallback. A remote may hold model files only
  because you put them there; inference runs on a local copy or on the mesh. VictorLinux refuses to start a model, an
  embedding model, a vision projector or an image model from a remote mount or any network filesystem, and the model list
  never offers those files.
- **No automatic sync or download.** Copies happen only when you start them in a file manager.
- **Credentials** are stored only in `config/remote-storage/credentials.json` on your state drive, mode 0600 inside a 0700
  folder. Saving them needs an explicit confirmation. They are never logged, never returned by the API, never shown again,
  and never placed on a command line or in a URL: SMB reads a 0600 credentials file, SSHFS reads the password from stdin or
  uses a 0600 key file, and rclone reads a 0600 config file that is deleted right after connecting. A credentials file that
  is readable by other accounts is refused.
- **Read-only by default.** Untick "mount read-only" only when you want to save to the remote.
- **Application state** (settings, chats, keys) can never live on a remote.
- Removing a remote disconnects it and deletes its saved credentials. Turning remote storage off disconnects every remote.
- No telemetry. The Control Center stays on 127.0.0.1.

## Where

Control Center > **Storage** > **Remote storage (optional)**. API: `GET /api/remote-storage`, `POST /api/remote-storage/enable|add|connect|disconnect|remove`.
Code: `airootfs/usr/local/lib/victorlinux/victorremote.py`, `cc_ext/remote_storage.py`, `web/ext/remote_storage.{html,js}`.

## Follow-ups

- Debian edition (Xfce + Tk Control Center): see [debian-edition/docs/REMOTE_STORAGE.md](../debian-edition/docs/REMOTE_STORAGE.md).
- Encrypted backups targeting a remote folder.
- `victor-storage` CLI subcommands for remotes.

## Testing

`python3 -m pytest -q tests/test_remote_storage.py` uses local fake servers only (`rclone serve webdav` and
`rclone serve sftp` on 127.0.0.1); no real cloud service is contacted. SMB and NFS mounts need root and were checked by
mount-command construction only. Nothing has been mounted from a real NAS or cloud account, and nothing has been booted
on real hardware.
