# VictorLinux as a primary OS and portable remote PC node

## Status and decisions

This change introduces a shared, owner-driven node CLI in the existing Arch, Debian and Pi build trees. It wraps the existing private Mesh and RustDeskV tools. It does not create a new network listener, job scheduler, credential system, OS installer or auto-start service.

Target modes: permanent Debian-based desktop installation, existing portable Arch/Debian images, and an explicitly enrolled portable or installed workstation/headless PC. The same VictorLinux coordinator on the primary PC remains the single task authority by default. A [planned opt-in Pi 5 hub](raspberry-pi.md#planned-pi-5-always-on-fleet-hub-pyra-claw) would move that authority to the Pi after explicit migration and use the PC as an on-demand worker; never run two independent coordinators for the same queues.

## Boot an authorized secondary PC

1. Prepare the current portable USB following [USB](usb.md) or the Debian USB guide. Boot from it using the computer's firmware boot menu; a USB insertion alone does not boot the OS. The hardware must be supported, powered on and connected to the network.
2. Choose persistent storage if you want to retain the mesh identity. Use a separately provisioned USB for each simultaneous PC. Do not clone a previously enrolled stick or share its identity.
3. On the secondary PC, at its local console, run:

```sh
victor-node status
victor-node enroll --url https://YOUR-HEADSCALE-HOST --name remote-pc-01
victor-node status
```

Use your own Headscale server and a short-lived key; the existing helper prompts for it without echoing. Nothing is embedded in the ISO. Network setup does not automatically authorize SSH or RustDeskV. This is mesh enrollment, not enrollment as a scheduled compute worker. See [Mesh](victorious-mesh.md).

4. If you want SSH, add only your primary PC's public key using the existing SSH tab or authorized_keys setup. Run `victor-node enable-ssh` on the secondary PC. Verify the listener and permissions locally; the setting alone is not proof. Configure your Headscale ACL to allow only your authorized controller to reach SSH. At the secondary PC console, read the SSH host public-key fingerprint and independently verify it on the primary PC before adding the host to known_hosts. Never accept an unverified host key or blindly trust ssh-keyscan. SSH host keys may change on live boot: verify again locally rather than automatically deleting the prior pin.
5. On the primary VictorLinux PC after its own enrollment:

```sh
victor-node peers
victor-node ssh 100.64.0.2
```

Replace the example with the actual online peer address. The helper rejects addresses outside supported mesh ranges and unknown/offline/ambiguous peers; uses native SSH with strict host-key checking, key authentication, no agent forwarding and no requested port forwarding. Peer discovery is not proof of a running service or a verified VictorLinux node. Custom mesh address ranges outside the existing VictorLinux ranges are not supported by this shortcut.

6. For desktop access use the existing private RustDeskV relay configuration, then `victor-node desktop-setup` on the secondary PC. See [RustDeskV](rustdeskv.md). Connect with the real RustDesk ID using your authorized client. The command is a wrapper: it does not replace the relay with a direct Mesh connection. Use `victor-node desktop-status` for real host status.

## Reconnection and stopping access

### Optional network-only boot reconnect (experimental)

A normal boot still leaves Mesh disabled. To reconnect automatically on an authorized PC **for that boot only**, first enroll interactively with your HTTPS Headscale endpoint and persistent storage. Turn all saved Mesh extras off (SSH, sharing, exit-node, Wake-on-LAN and Taildrop). At the bootloader, edit the kernel command line and append the exact token:

```text
victor.mesh-reconnect=1
```

Use only media and computers you control or have permission to administer. Do not bake this option into a generic roaming USB or clone an enrolled USB's state. The conditional systemd unit waits for the storage and network setup and attempts one reconnect using the already saved identity; it will not create an identity, read a pre-auth key, or enable the saved optional services. A missing, temporary, malformed or unsafe enrollment, ambiguous flag, non-HTTPS endpoint or enabled saved extra is refused. This is an explicit boot option, **not** a cryptographic per-host consent record or trust mechanism for hostile media. This preview is for trusted USB drives. Do not use it to connect without the host owner's knowledge.

```sh
systemctl status victor-mesh-boot.service
victor-node status
```

On a Wi-Fi-only machine that requires interactive network login, the network may not be ready at boot; use `victor-node reconnect` manually when ready. The normal manual reconnect can restore separately configured extras; the boot-only path cannot. Headscale ACLs still govern who can reach a node; SSH keys and RustDeskV remain independently authorized. Removing the token on the next boot disables this reconnect path, and `victor-node disconnect` stops the current Mesh connection. If a USB is lost, revoke its identity on Headscale.

Permanent unattended remote desktop/SSH access and verified per-machine approval across USB moves remain separate work. The unit and policy are covered by fixture and staging tests, not physical-network or reboot verification yet.

`victor-node disconnect` disconnects the mesh, not the independent RustDesk host. Run `victor-node desktop-stop` to disable unattended desktop access, and `victor-node disable-ssh` to turn off SSH in the saved settings. Revoke the node on Headscale if the drive is lost; rotate exposed credentials. None of these commands grants access to the host's internal disks. Physical BIOS/power-off access requires separate KVM/power-management hardware.

## Permanent installation roadmap

The current Debian live-build uses `--debian-installer none`. Do not treat the USB flash writer as a permanent OS installer. The new `victor-install-check` reports architecture, boot firmware and block devices, including mounted partitions and filesystem types. It is read-only, marks all disks unapproved and never formats or selects a target. An unmounted disk may contain valuable data.

Next implementation stages (not shipped by this change):

- Integrate a maintained Debian-compatible graphical installer on a dedicated opt-in build profile; preserve Try/Live mode unchanged. Validate package and installer compatibility against the pinned Debian release.
- Define permanent user creation (no live autologin or inherited permissive live sudo), encryption, UEFI/BIOS bootloader and recovery, signed security updates and rollback/backup strategy. Audit all live-only hooks, storage paths, masked update timers and root helper rules before any real disk writes.
- Build and boot QEMU images with disposable disks; test blank-disk install, preserving an existing OS, encryption, installer cancellation, wrong-disk refusal, reboot without USB, updates and GPU detection. Do not test against an owner's only disk.
- Support shared Control Center, Mesh, RustDeskV and existing coordinator with explicit service enablement. Add authenticated Linux compute workers to the existing coordinator instead of a second scheduler; distinguish hardware inventory from live executable capabilities. Test private LAN/VPN, disconnected nodes and revocation.
- After QEMU and CI pass, test physical desktop and portable hardware. Never overwrite the existing Ubuntu installation without a tested backup and recovery plan.

## Verification

`python3 -m unittest discover -s fleet/tests -p test_node.py -v` covers command routing, enrollment refusal, strict peer checks, explicit service control and read-only inventory using fixtures. CI also stages the shared binaries. These tests do not demonstrate physical boots, real SSH, desktop access, or a permanent installation.

## PC fleet dashboard

In the Arch Control Center Fleet screen, or Debian/Pi desktop PC fleet tab, refresh to list peers tagged `tag:victorlinux` or `tag:victorlinux-pi`. Discovery shows network reachability only. Select an online peer to open a native SSH terminal or explicitly request hardware inventory over already-authorized, strict host-key-checked SSH. The inventory is remote self-reported CPU, RAM, root filesystem capacity and GPU PCI IDs/available sysfs VRAM data, not measured AI throughput. It executes only the fixed `victor-node hardware` command; the same command works locally without Mesh. The RustDesk button opens the installed client; enter the separately authorized ID yourself. No SSH credentials, RustDesk IDs, arbitrary remote commands or additional remote listeners are stored by this screen. Distributed PC job execution, file transfer UI and automatic desktop/SSH authorization are not part of this change.
