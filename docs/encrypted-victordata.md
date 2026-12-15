# Encrypted VICTORDATA

Opt-in LUKS2 for the persistence partition on a **new** stick. An existing plain `VICTORDATA` keeps working and is not converted unless you confirm a separate migration.

Both flag pairs mean the same thing: `--encrypt` / `--encrypt-data`, and `--encrypt-confirm` / `--confirm-encrypt`. The confirmation is the exact text `ENCRYPT` plus the device you named (`ENCRYPT /dev/sdX` for the whole stick, and the same form for one partition when migrating). The passphrase is typed twice, or read from `--passphrase-fd` in tests. It is not put on the command line, in a file, or in the log. cryptsetup uses argon2id when that build of cryptsetup supports it.

Creating the partition formats it. The tools refuse any device other than the one you confirmed, and they refuse the disk the running system booted from.

At boot the initramfs asks for the passphrase (Arch mkinitcpio hook and Debian `init-bottom`, which live-boot actually runs). Enter, or no answer before the timeout (`victordata.timeout`, otherwise 120 seconds), continues with a temporary session and says that nothing will be saved. If the disk shows up only after the initramfs, `victor-datacrypt-console.service` asks the same question and does not take the console when no encrypted VICTORDATA is attached.

- Arch: `victor-storage unlock`, `victor-storage passphrase`, `victor-storage encrypt-existing DEVICE --confirm 'ENCRYPT DEVICE'`
- Debian and Pi: `victor-ctl storage unlock`, `victor-ctl storage passphrase`, `victor-ctl storage encrypt-existing DEVICE --confirm 'ENCRYPT DEVICE'`

In-place migration needs at least 288 MiB free and checks that before it changes the filesystem. The Pi image stays plain ext4 until the first-boot grow has finished.

Victorious Flash (desktop and Android) still writes a raw ISO and does not create this partition. A phone-hosted read-only ISO does not ask for a passphrase.

Loopback tests cover confirmation, format, unlock, passphrase change, a full disk left untouched, and migration. The QEMU `encrypted` mode is in the Arch and Debian ISO workflows. None of that is a physical-hardware boot.
