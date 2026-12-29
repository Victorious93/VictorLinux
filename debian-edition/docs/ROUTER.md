# Your OpenWrt router: status and safe changes

Labels: **[Certain]** = in the code and covered by tests; **[Likely]** = reasoned, not tried on a real router;
**[Guessing]** = not confirmed.

Control Center → **Router** tab, or `victor-router status`, shows your OpenWrt router's model and firmware, whether the
internet link is up, each Wi-Fi network with how many devices are on it, and the devices that got an address from the
router. VictorLinux talks to the router itself; the Victorious Mesh phone app is not needed. Status only reads. Optional
**safe changes** (below) turn a Wi-Fi radio, a Wi-Fi network or a VPN interface on or off, and the router undoes each
change by itself after 2 minutes unless you keep it.

## One-time setup on the router

VictorLinux uses a router account that can only read a short list of status calls, never `root`. `victor-router acl`
(or **Router steps** in the tab) prints exactly what to do on the router:

1. Save the read-only ACL as `/usr/share/rpcd/acl.d/victorlinux-read.json` (it allows `system board/info`,
   `network.interface dump`, `luci-rpc getDHCPLeases` and `iwinfo devices/info/assoclist`, read only).
2. `uhttpd -m 'YOUR-LONG-PASSWORD'` prints a password hash.
3. Add a `config login` section to `/etc/config/rpcd` with `option username 'victorlinux'`, that hash, and
   `list read 'victorlinux-read'`.
4. `/etc/init.d/rpcd restart`.

These are the router's own rpcd login and ACL files [Likely: from OpenWrt's rpcd documentation, not tried on your
MX5500]. The router needs LuCI (it provides the `/ubus` web endpoint, `luci-rpc` and `rpcd-mod-iwinfo`).

## On the PC

```sh
victor-router fingerprint --url https://192.168.1.1     # compare with the router (see below)
victor-router setup --url https://192.168.1.1 --user victorlinux
victor-router status
victor-router forget
```

How it stays safe [Certain, `debian-edition/tests/test_router.py`, against a fake router on 127.0.0.1]:

- **Certificate pinning.** OpenWrt's HTTPS certificate is self-signed, so normal checks cannot work. On setup you
  compare its SHA-256 fingerprint with the router's (`openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256`
  on the router) and confirm. Every later connection checks the same fingerprint **before** the password is sent and
  refuses if it changed.
- `http://` is accepted only for a private address (10/8, 172.16/12, 192.168/16, link-local, loopback, IPv6 ULA) or a
  `.lan`/`.local`/`.home.arpa` name, because the password would cross your network unencrypted.
- The PC refuses to send any call that is not on the read list, and `root` is refused as the account.
- The address, user, password and pin are kept in your data folder at `secrets/router.json` (folder 0700, file 0600).
  On a temporary session they are gone at power-off. No root helper is involved.

## Safe changes (optional): Wi-Fi and VPN on or off

In the **Router** tab: **Show switches**, pick one, **Turn on** or **Turn off**, answer the question, then **Keep
change** within the countdown (or **Undo now**). If you do nothing, the router puts the old setting back. A change that
is still waiting shows again when you reopen the tab. Or from a terminal:

```sh
victor-router acl --changes            # the one-time step on the router (below)
victor-router switches                 # what can be switched, and whether each is on
victor-router change wifi-net:guest on # asks first; --yes skips the question
victor-router keep                     # keep it (within 2 minutes)
victor-router undo                     # or put it back now
victor-router pending                  # the change waiting for keep or undo, if any
```

**How the 2-minute undo works** [Certain for rpcd's code, read 2026-12-29 at `openwrt/rpcd` `uci.c`; Likely on your
router]: VictorLinux sends `uci set` (one `disabled` option), then `uci apply` with `rollback: true, timeout: 120`. rpcd
copies the old settings, saves the new ones and reloads. If `uci confirm` from the same login session does not arrive
within 120 seconds, rpcd puts the old settings back and reloads again, **on the router, without the PC**. So if a change
cuts this PC off (for example you turn off the Wi-Fi it uses), the router turns it back on by itself. **Keep** sends
`uci confirm`; **Undo** sends `uci rollback`. VictorLinux never sends a plain `uci commit`.

What VictorLinux will change [Certain, `debian-edition/tests/test_router_change.py`, against a fake rpcd]:

- Only the `disabled` option of a `wifi-device` (a Wi-Fi radio) or `wifi-iface` (a Wi-Fi network) in
  `/etc/config/wireless`, or of a VPN `interface` in `/etc/config/network` (proto WireGuard, OpenVPN, OpenConnect, vpnc,
  strongSwan, PPTP, L2TP, SSTP, ZeroTier, Tailscale). LAN, WAN, loopback and every other interface are refused before
  anything is sent. A disabled VPN interface is taken out by netifd until you turn it back on [Certain, netifd
  `config.c`].
- One change at a time. A second one, or one while LuCI has a change waiting, is refused and the staged change is
  dropped (`uci revert`).
- Changes need `https://` with the certificate you confirmed; a plain `http://` router stays read-only.
- If the answer to `uci apply` is lost (for example the network reloaded), VictorLinux says it cannot tell whether
  the router took the change; Keep and Undo still work if it did.
- The waiting change (its login session, which works for 5 minutes at most on rpcd's default) is kept in
  `secrets/router-pending.json` (0600) until Keep, Undo or the end of the 2 minutes. Screens never show the session.
- Not offered: firewall changes, port forwards, LAN or WAN settings, Wi-Fi passwords. They stay out because a mistake
  there can lock you out in ways a 2-minute undo may not cover.

**The one-time step on the router.** `victor-router acl --changes` (or **Router steps** in the tab) prints it:

1. Save the change ACL as `/usr/share/rpcd/acl.d/victorlinux-change.json`. It allows `uci get` (read) and `uci set`,
   `revert`, `apply`, `confirm`, `rollback` (write), for the `wireless` and `network` configs only.
2. Add `list write 'victorlinux-change'` to the same `victorlinux` login in `/etc/config/rpcd`.
3. `/etc/init.d/rpcd restart`.

Be aware [Certain, rpcd ACLs work per config file]: the router lets this account change anything in
`/etc/config/wireless` and `/etc/config/network`, and read them, including the Wi-Fi password and VPN private keys.
VictorLinux itself sends only the `disabled` changes above and copies only names, SSIDs and on/off states out of those
files (tested: keys never appear in its output). If you do not want that, skip this step: status keeps working.

Not covered by the undo [Likely]: if the router reboots or rpcd restarts inside the 2 minutes, the snapshot lives in
`/var/run` and is lost, so the new setting stays. Turn it back with `victor-router change ... on|off` or LuCI.

Not tested [Likely]: a real OpenWrt router, real LuCI answers on your firmware version, IPv6-only setups. Nothing here
has run against your MX5500.
