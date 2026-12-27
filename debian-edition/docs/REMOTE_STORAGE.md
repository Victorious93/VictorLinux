# Remote storage (Debian edition, optional)

Attach a network share or a cloud storage account you choose as an extra place for **files**: SMB/CIFS, NFS, SSHFS
(SFTP), WebDAV, or a cloud provider through rclone. This is the same feature as the Arch edition and uses the same
shared module, \`victorremote.py\` (copied in from the Arch edition at build time). See
[../../docs/remote-storage.md](../../docs/remote-storage.md) for the full rules.

## Where

- Control Center (Tk) > **Remote storage** tab.
- Command line: \`victor-ctl remote status | enable | disable | add --definition-stdin | connect ID --confirm | disconnect ID | remove ID | destinations\`.
  \`add\` reads one JSON remote definition on stdin, so credentials never appear on a command line.
- SMB and NFS mounts run through the privileged helper: \`victor-priv remote-mount ID\` / \`remote-umount ID\`.

## Rules

- **Off by default.** Nothing is contacted until you turn remote storage on, save a remote and press **Connect**
  (after confirming the address). Settings are saved on the active data root (a \`VICTORDATA\` partition or a temporary
  session) under \`config/remote-storage/\`.
- **Files only.** Remote storage is never used for AI inference or as a model fallback. \`victor-ctl llama start\`
  refuses a model or vision projector that is on a remote mount or any network filesystem, the model list never offers
  such files, and image generation refuses a model on remote storage.
- **Credentials** are kept only in \`config/remote-storage/credentials.json\` on the data root, mode 0600 inside a 0700
  folder. Saving them needs an explicit confirmation. They are never logged, never printed by \`victor-ctl\`, never shown
  again, and never placed on a command line or in a URL. A credentials file readable by other accounts is refused.
- **Read-only by default.** Untick "Mount read-only" only when you want to save to the remote.
- **Nothing listens at boot.** `nfs-common` brings `rpcbind`, which would listen on port 111 on all addresses, so
  `rpcbind.service` and `rpcbind.socket` are masked. NFSv4 mounts do not need it; an NFSv3-only server may not mount.
- No automatic sync or download, no telemetry, no runtime downloads. The helper tools (\`cifs-utils\`, \`nfs-common\`,
  \`sshfs\`, \`rclone\`, \`fuse3\`) ship in the image; a missing tool only shows that protocol as unavailable.
- Removing a remote disconnects it and deletes its saved credentials. Turning remote storage off disconnects every remote.

## Tk tab limits

The tab covers the common fields (type, name, host, share or export, folder, WebDAV URL, user name, cloud type,
password, roles, read-only). For an SSH private key, provider options or provider secrets, use
\`victor-ctl remote add --definition-stdin\` with the JSON definition.

## Testing

\`python3 -m unittest debian-edition/tests/test_debian_remote_storage.py\` uses temporary folders only. Nothing is
mounted, and no network share or cloud service is contacted. SMB and NFS mounts are checked by mount-command
construction only. Nothing has been mounted from a real NAS or cloud account, and nothing has been booted on real
hardware.
