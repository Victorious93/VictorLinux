# Encrypted drives (LUKS): unlock, use, lock

VictorLinux can unlock an **existing** LUKS1 or LUKS2 drive with a passphrase (or a key file), mount it read-only or read-write **in place**, let you use it for models and files like any other drive, and lock it again. It never creates, formats, re-keys or repairs an encrypted volume and never writes the LUKS header. (Creating a new encrypted VICTORDATA stick is a separate feature.)

## Arch edition

CLI:

```
victor-storage list                                # an encrypted drive shows LOCKED (or UNLOCKED once open)
victor-storage unlock DRIVE                        # asks for the passphrase without echo
victor-storage unlock DRIVE --read-only
victor-storage unlock DRIVE --keyfile /path/to/keyfile
echo -n 'passphrase' | victor-storage unlock DRIVE --passphrase-stdin
victor-storage use models VOLUME --folder models   # VOLUME = the volume inside (printed after unlocking)
victor-storage lock DRIVE                          # DRIVE or the volume inside it
```

Control Center (127.0.0.1): the **Encrypted drives** tab lists LUKS drives, unlocks them (passphrase or key file path, optional read-only) and locks them. The volume inside then appears under Storage like any drive.

## Debian edition (and the Raspberry Pi images)

`victor-ctl luks list | unlock DRIVE [--read-only] [--keyfile FILE] [--passphrase-stdin] | lock DRIVE`, and an **Encrypted drives** tab in the Tk Control Center. The Debian edition has no multi-drive destinations yet ([PERSISTENCE.md](../debian-edition/docs/PERSISTENCE.md)), so an unlocked drive is mounted at `/mnt/victor-vol/<filesystem UUID>` and you pick models from there with the file chooser (it opens in that folder).

## What it guarantees

* **Passphrases are never in a command line, environment variable, log, file or error message.** They go to `cryptsetup` on stdin (`--key-file=-`). A key file is read by the program you run as you (symbolic links are refused) and its bytes are sent the same way; its path is never given to the root helper. Unlocking is one passphrase **or** one key file, not both.
* Only `cryptsetup open`, `close`, `isLuks` and `luksDump` (header read) are ever run (`luksunlock.py`; a test fails if any other cryptsetup command appears). Tests with real LUKS1 and LUKS2 images check the header bytes are identical after unlock and lock.
* Mappings are named `victor-luks-<LUKS UUID>`; VictorLinux only locks what it unlocked. Mounts use `nosuid,nodev,noexec`. A volume that will not mount read-write is mounted read-only and reported; nothing is repaired or forced.
* The volume inside is checked: if it holds something VictorLinux cannot use (for example LVM), it is locked again and nothing is changed.
* **Locking** unmounts the drive, then closes the mapping. If files are open, it says so and changes nothing. All drives unlocked from VictorLinux are unmounted and locked at shutdown (`victor-luks-close.service`).
* A saved destination on an encrypted drive shows **locked** (not "missing") until you unlock it again. Nothing is unlocked automatically at boot: there is no stored passphrase.
* Application state (settings, chats, keys) cannot be put on an unlocked drive, because it could not unlock itself at the next boot. Use it for models, downloads, documents, outputs and backups.
* `cryptsetup` is in both editions' package lists. BitLocker and VeraCrypt are not supported and stay locked. LUKS2 needs RAM for key derivation; a small PC may say so.

## Tests

`tests/test_luks_unlock.py` (shared logic, volume model, helper flow, CLI, Control Center, packaging, real header checks), `debian-edition/tests/test_luks.py`, `tests/browser_luks.js`, and `tests/test_luks_loop.py` (real unlock, mount, write, lock and shutdown-close on loop devices; needs root and dm-crypt, run in CI). **Not run: a real physical encrypted drive on real hardware, or a booted image.**
