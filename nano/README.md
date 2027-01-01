# VictorLinux Nano terminal preview

Victorious <Victorious93@users.noreply.github.com> · Fleet Guide · 2026-12-31

Use the same Pi shell from a Linux PC and a phone with VictorSuite and OpenSSH.
This optional client targets one trusted Pi. It starts no server and changes no startup settings.

## Prepare the Pi

Use a headless Raspberry Pi OS installation with a non-root account, SSH key login and tmux.
For USB, configure [USB Ethernet gadget mode](https://www.raspberrypi.com/news/usb-gadget-mode-in-raspberry-pi-os-ssh-over-usb/)
on a data-capable attachment. For the phone, put the Pi and phone on a reachable private Wi-Fi network.
On the Pi console check the addresses and display its public host key.

```sh
sudo apt-get install tmux
ip -4 address
cut -d ' ' -f 1,2 /etc/ssh/ssh_host_ed25519_key.pub
```

## Enroll each client once

From the client shell, create a separate passphrase-protected key per device. Keep existing keys if already set up.

```sh
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
ssh-keygen -t ed25519 -f "$HOME/.ssh/nano_key"
cat "$HOME/.ssh/nano_key.pub"
```

Append that public line to the Pi user's ~/.ssh/authorized_keys through a trusted console.
Keep the directory mode 700 and file mode 600. On each client create ~/.ssh/nano_hosts
with exactly one line containing the alias followed by the two fields from the Pi console.
Replace BASE64_PUBLIC_KEY with the actual public key.

```text
victor-nano ssh-ed25519 BASE64_PUBLIC_KEY
```

## Connect

From this folder, substitute your Pi account and address. Use Wi-Fi on the phone.
The same Pi host key authenticates both paths. Use separate Pi accounts for separate people.
Clients on the same account share input and can see everything in the session.

```sh
sh connect.sh owner 10.12.194.1
```

Press Ctrl+B then D to detach. Reconnect to resume. Exiting the last shell or losing Pi power ends the session.
A USB-powered Pi needs independent power for handoff after unplugging.

## Optional Linux PC launcher

In a Debian desktop session with Python 3, iproute2, openssh-client and x-terminal-emulator,
find the dedicated USB interface with `ip -br address`. Run the watcher in the foreground.
Use your actual interface and Pi USB IPv4 address.

```sh
python3 watch.py usb0 owner 10.12.194.1
```

Stop with Ctrl+C. The watcher checks for a direct route and the expected public key.
The SSH client independently verifies the host at login. A window opens once per observed route attachment.
Some terminal emulators block until closed. Use the manual command to reopen.
No Windows launcher, Android auto-launch, Bluetooth discovery or Pi image is included.

## Verification and roadmap

Run `python3 -m unittest discover -s nano` from the repository root.
On hardware, confirm no launch for another Pi, one window for a trusted Pi, then detach and
resume in VictorSuite over Wi-Fi with the Pi still powered. Check reconnect after USB removal.
Next steps are hardware validation, a VictorSuite shortcut using its existing pinned SSH work,
and a Windows launcher with the same opt-in policy.
