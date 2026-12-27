# Your OpenWrt router, read-only

Labels: **[Certain]** = in the code and covered by tests; **[Likely]** = reasoned, not tried on a real router;
**[Guessing]** = not confirmed.

Control Center → **Router** tab, or `victor-router status`, shows your OpenWrt router's model and firmware, whether the
internet link is up, each Wi-Fi network with how many devices are on it, and the devices that got an address from the
router. VictorLinux talks to the router itself; the Victorious Mesh phone app is not needed. **It never changes anything
on the router**: changing settings is a separate, later feature.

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

Not tested [Likely]: a real OpenWrt router, real LuCI answers on your firmware version, IPv6-only setups.
