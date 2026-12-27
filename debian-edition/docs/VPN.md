# Connecting to your own WireGuard VPN

Labels: **[Certain]** = in the code and covered by tests; **[Likely]** = reasoned, not tried on hardware;
**[Guessing]** = not confirmed.

VictorLinux can connect to a WireGuard VPN you already run, for example on your Raspberry Pi, a phone or a server. It
uses NetworkManager's built-in WireGuard support; nothing else is installed except `zbar-tools` to read QR codes.
VictorLinux does not run a VPN server here (that is a later, separate choice).

## Import

1. On your server, make a client (peer) for this PC and export its config (`.conf`) or show its QR code.
2. Control Center → **VPN** tab → **Import config file…** or **Import QR picture…** (a photo or screenshot of the code),
   or in a terminal:

```sh
victor-vpn import pi.conf --name pi        # becomes the connection wg-pi
victor-vpn import-qr qr.png --name pi
victor-vpn list
victor-vpn up wg-pi        # connect
victor-vpn down wg-pi      # disconnect
victor-vpn remove wg-pi
```

Importing asks for your **owner password** (when one is set), because a new VPN can carry all of this PC's traffic and
a program running as the owner must not add one quietly. Connecting and disconnecting do not ask.

## What is checked [Certain, `debian-edition/tests/test_vpn.py`]

- Only plain WireGuard settings are accepted: `[Interface]` PrivateKey, Address, DNS, MTU, ListenPort, FwMark and
  `[Peer]` PublicKey, PresharedKey, AllowedIPs, Endpoint, PersistentKeepalive. **`PreUp`/`PostUp`/`PreDown`/`PostDown`,
  `SaveConfig` and `Table` are refused**: in `wg-quick` they run commands as root.
- Keys must be real 32-byte WireGuard keys, addresses must parse, the endpoint must be `host:port`.
- The config goes to NetworkManager through a `0600` file in a root-only temporary directory that is deleted straight
  away. NetworkManager keeps the private key in its root-only store (`/etc/NetworkManager/system-connections/`). The
  key is never printed; errors are shown with the private and preshared keys hidden.
- An imported VPN **never connects by itself** (`connection.autoconnect no`), and the import leaves it off.
- Only connections named `wg-<name>` and of type WireGuard can be connected, disconnected or removed through the helper.
- If AllowedIPs is `0.0.0.0/0` or `::/0`, the screen and the CLI say that the VPN carries all internet traffic.

The firewall needs no change: the VPN is outgoing, and its replies are allowed as established traffic.

## Not tested yet [Likely]

A real connection to a real WireGuard server, on real hardware. On a temporary (live) session an imported VPN is gone
after power-off; on an installed PC it stays. DNS from the config is applied by NetworkManager while connected.
