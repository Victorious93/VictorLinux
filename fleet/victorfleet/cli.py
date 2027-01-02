"""victor-fleet: owner CLI. Talks to the running coordinator over its private Unix socket (never to the network).
`serve` runs the coordinator in the foreground (systemd unit or a terminal). Everything else is a client."""
import argparse, http.client, json, os, signal, socket, sys, time
from . import persistence


class UnixConn(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost"); self.path = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX); self.sock.settimeout(60); self.sock.connect(self.path)


def sock_path():
    d = os.environ.get("VICTOR_FLEET_DIR") or persistence.resolve()["path"]
    return os.path.join(d, "admin.sock")


def call(method, path, body=None):
    try:
        c = UnixConn(sock_path())
        c.request(method, path, json.dumps(body or {}) if method == "POST" else None, {"Content-Type": "application/json"})
        r = c.getresponse(); data = json.loads(r.read() or b"{}")
    except (FileNotFoundError, ConnectionRefusedError):
        print("ERROR: the fleet coordinator is not running (start it with: victor-fleet start)", file=sys.stderr); sys.exit(3)
    if r.status != 200:
        print(f"ERROR: {data.get('error', {}).get('message', data)}", file=sys.stderr); sys.exit(2)
    return data


def show(obj):
    print(json.dumps(obj, indent=2, default=str))


def model_aliases(text):
    """'*', 'none', or a comma-separated alias list for `victor-fleet model-link set`."""
    text = (text or "").strip()
    if text == "*":
        return "*"
    if text == "none":
        return []
    names = [part.strip() for part in text.split(",")]
    if not names or any(not part for part in names):
        raise ValueError("use *, none, or comma-separated model aliases")
    return names


def data_dir():
    return os.environ.get("VICTOR_FLEET_DIR") or persistence.resolve()["path"]


def running_pid():
    try:
        pid = int(open(os.path.join(data_dir(), "coordinator.pid")).read())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def start_bg():
    import subprocess
    if running_pid():
        print(f"already running (pid {running_pid()})"); return
    d = data_dir(); os.makedirs(d, mode=0o700, exist_ok=True)
    log = open(os.path.join(d, "coordinator.log"), "ab")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.environ.get("PYTHONPATH")])))
    subprocess.Popen([sys.executable, "-m", "victorfleet.cli", "serve"], stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    for _ in range(50):
        time.sleep(0.2)
        if os.path.exists(sock_path()) and running_pid():
            print(f"coordinator started (pid {running_pid()}); local-only unless you enabled fleet networking"); return
    print("ERROR: coordinator did not come up; see: victor-fleet logs --file", file=sys.stderr); sys.exit(3)


def stop_bg():
    pid = running_pid()
    if not pid:
        print("not running"); return
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        time.sleep(0.2)
        if not running_pid():
            print("stopped"); return
    print("ERROR: coordinator did not stop within 10s", file=sys.stderr); sys.exit(3)


def serve(args):
    from .server import FleetService, load_config, save_config
    override = {"default_deny_inference": True} if getattr(args, "default_deny_inference", False) else None
    svc = FleetService(cfg_override=override)
    with open(os.path.join(svc.dir, "coordinator.pid"), "w") as f:
        f.write(str(os.getpid()))
    if svc.persistence["durable"] is False:
        print(f"WARNING: fleet state is NOT durable: {svc.persistence['reason']}", file=sys.stderr)
    svc.start()
    print(f"victor-fleet coordinator on https://{svc.bind}:{svc.port}  fingerprint sha256:{svc.fingerprint}", flush=True)
    stop = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.append(1))
    while not stop:
        time.sleep(0.5)
    svc.stop()
    try: os.unlink(os.path.join(svc.dir, "coordinator.pid"))
    except OSError: pass


def print_features(rows):
    for d in rows:
        f = d.get("features", {})
        print(f"{d['id']}  {d['name']}  connected={d['connected']}")
        for k in ("terminal", "shell_oneshot", "terminal_root", "messaging_sms", "messaging_email", "mic_droidcommand", "mic_keyboard", "remote_wipe", "remote_wipe_phone"):
            x = f.get(k, {})
            print(f"    {k:16} {x.get('state','?'):28} {x.get('action') or ''}")


def terminal_doctor(rows, device=None, output=print):
    """Read-only readiness check; no command is dispatched and no pairing data is exposed."""
    selected = [d for d in rows if device is None or d.get("id") == device]
    if not selected:
        output(f"No paired device found: {device}" if device else "No paired phones. Run victor-fleet pair first.")
        return 2
    ready = True
    for dev in selected:
        features = dev.get("features") or {}
        name = dev.get("name") or dev.get("id") or "unknown"
        dev_id = dev.get("id") or "unknown"
        connected = bool(dev.get("connected"))
        terminal = features.get("terminal") or {}
        oneshot = features.get("shell_oneshot") or {}
        ok = connected and terminal.get("state") == "ready" and oneshot.get("state") == "ready"
        ready = ready and ok
        output(f"{dev_id} ({name}): {'READY' if ok else 'NOT READY'}")
        if not connected:
            output("  Phone offline: open DroidCommand-AI and enable its paired fleet worker.")
        for label, value in (("terminal", terminal), ("shell_oneshot", oneshot)):
            state = value.get("state") or "unknown"
            output(f"  {label}: {state}")
            if state != "ready":
                output(f"    {value.get('action') or 'Check VictorSuite broker availability and DroidCommand worker pairing.'}")
        if ok:
            output(f"  Next: victor-fleet exec {dev_id} --shell 'printf hello'")
            output("  The phone owner must approve the command in VictorSuite.")
    return 0 if ready else 3


def _open(a, mode, command=None):
    cols, rows = 80, 24
    try:
        sz = os.get_terminal_size(); cols, rows = sz.columns, sz.lines
    except OSError:
        pass
    who = "victorlinux:" + (os.environ.get("USER") or "owner") + "@" + socket.gethostname()
    return call("POST", "/terminal", {"device": a.device, "desktop": who, "mode": mode, "privilege": "root" if a.privileged else "user",
                                      "command": command, "cols": cols, "rows": rows})


def cmd_terminal(a):
    from . import desktop
    r = _open(a, "interactive")
    rel = desktop.Relay(call, r["session_id"], r["attach_token"])
    st = desktop.wait_open(rel, lambda s: print(s, file=sys.stderr))
    if st != "open":
        print(f"terminal not opened: {st}" + (f" ({rel.reason})" if rel.reason else ""), file=sys.stderr); return 4
    print("connected. Press Enter then ~. to detach.", file=sys.stderr)
    status = desktop.run_terminal(rel)
    print(f"\r\nsession ended: {rel.state}" + (f" ({rel.reason})" if rel.reason else ""), file=sys.stderr)
    return status if isinstance(status, int) else 0


def cmd_exec(a):
    import shlex
    from . import desktop
    cmd = a.shell if a.shell else (" ".join(shlex.quote(x) for x in a.argv) if a.argv else None)
    if not cmd:
        print("ERROR: give a command (after --) or --shell 'cmd'", file=sys.stderr); return 2
    r = _open(a, "oneshot", cmd)
    rel = desktop.Relay(call, r["session_id"], r["attach_token"])
    st = desktop.wait_open(rel, lambda s: print(s, file=sys.stderr))
    finished_fast = st == "closed" and (rel.exit_status is not None or any(c["kind"] == "exit" for c in rel.backlog))   # ran and ended before we looked
    if st != "open" and not finished_fast:
        print(f"command not run: {st}" + (f" ({rel.reason})" if rel.reason else ""), file=sys.stderr); return 4
    status = desktop.run_oneshot(rel)
    if status is None:
        print(f"no exit status was reported ({rel.state}: {rel.reason})", file=sys.stderr); return 5
    return status


def cmd_verify_shell(a):
    """Exercise the REAL coordinator -> DroidCommand -> VictorSuite path.

    Uses only a harmless printf and no root. The phone owner must approve it.
    A matching stdout alone is insufficient: require a real zero exit status.
    """
    import secrets
    import shlex
    from . import desktop, shell_verify

    rows = call("GET", "/status")["devices"]
    if terminal_doctor(rows, a.device) != 0:
        return 3
    marker = secrets.token_hex(16)
    command = "printf '%s\\n' " + shlex.quote("VICTOR-FLEET-VERIFY:" + marker)
    try:
        session = _open(a, "oneshot", command)
        relay = desktop.Relay(call, session["session_id"], session["attach_token"])
        state = desktop.wait_open(relay, lambda message: print(message, file=sys.stderr))
        finished_fast = state == "closed" and (
            relay.exit_status is not None or any(c["kind"] == "exit" for c in relay.backlog)
        )
        if state != "open" and not finished_fast:
            print(f"FAIL: phone did not approve the test ({state}: {relay.reason})", file=sys.stderr)
            return 4
        stdout = shell_verify.BoundedCapture()
        stderr = shell_verify.BoundedCapture()
        status = desktop.run_oneshot(relay, stdout, stderr)
    except Exception as exc:
        print("FAIL: no authenticated shell result (" + type(exc).__name__ + ")", file=sys.stderr)
        return 5
    if not shell_verify.verify_output(marker, stdout, stderr, status):
        print("FAIL: command output or exit status differed from the expected test result.", file=sys.stderr)
        return 5
    print("PASS: paired phone returned the exact approved command output and exit status 0.")
    return 0


def cmd_wipe(a):
    """Signed remote wipe of a lost phone: its Island work profile, or (rooted phones whose owner turned it on in
    DroidCommand) the whole phone."""
    if a.wcmd == "list": return show(call("GET", "/wipes"))
    if a.wcmd == "status": return show(call("GET", f"/wipes/{a.wipe_id}"))
    if a.wcmd == "cancel": return show(call("POST", f"/wipes/{a.wipe_id}/cancel"))
    what = "Island" if a.wcmd == "island" else "the WHOLE phone"
    if a.confirm != a.device:
        print(f"ERROR: to erase {what} on that phone, repeat its device id: --confirm " + a.device, file=sys.stderr); return 2
    body = {"device": a.device, "scope": a.wcmd, "confirm": a.confirm, "lifetime_s": (a.days or 7) * 86400}
    if a.wcmd == "phone":
        if not a.erase_everything:
            print("ERROR: a whole-phone wipe factory-resets the phone and erases everything on it; add --erase-everything",
                  file=sys.stderr); return 2
        body["erase_everything"] = True
    r = call("POST", "/wipes", body)
    if a.wcmd == "phone":
        print("Wipe queued and signed. The next time DroidCommand connects, the phone factory-resets if its whole-phone wipe "
              "is on (rooted phones only); if root fails there, it erases Island instead. It can be cancelled only until the "
              "phone picks it up.", file=sys.stderr)
    else:
        print("Wipe queued and signed. The phone erases Island the next time DroidCommand connects, if the remote wipe is on in "
              "VictorLaunch there. It can be cancelled only until the phone picks it up.", file=sys.stderr)
    return show({k: r[k] for k in ("id", "device_id", "scope", "state", "expires_ms")})


def cmd_mic(a):
    """Hand a phone-microphone offer to a paired phone. The offer (it holds a one-time secret) is read from stdin or a
    0600 file so it never appears in the process list or shell history, and it is never printed."""
    if a.micmd == "list": return show(call("GET", "/mic-offers"))
    if a.micmd == "status": return show(call("GET", f"/mic-offers/{a.offer_id}"))
    raw = (open(a.offer_file).read() if a.offer_file else sys.stdin.readline()).strip()
    parts = raw.split(";")
    if parts[0] != "vmic1" or len(parts) != 10:
        print("ERROR: expected one vmic1 offer line (from victor-mic serve)", file=sys.stderr); return 2
    r = call("POST", "/mic-offers", {"device": a.device, "provider": parts[7], "offer": raw, "pc_name": a.pc_name or socket.gethostname(),
                                     "expires_ms": int(parts[9]) * 1000})
    print("Offer handed to the phone. Open the microphone screen there and tap Start; nothing starts on its own.", file=sys.stderr)
    return show({k: r[k] for k in ("id", "device_id", "provider", "state")})



_DRAFT_READINESS = {
    "ready": "Owner review is still required on the phone.",
    "offline": "Open DroidCommand-AI on the phone and check its connection.",
    "disabled": "Enable the phone in the fleet list.",
    "paused": "Resume the phone in the fleet list.",
    "revoked": "Pair the phone again only if it should be trusted.",
    "permission_needed": "Review the Drafts grant in VictorSMS Connected apps.",
    "owner_interaction_required": "Open VictorSMS and complete the owner action.",
    "not_installed": "Install VictorSMS and pair it with DroidCommand-AI.",
    "untrusted": "Verify the app certificate before re-pairing.",
    "version_outdated": "Check for compatible DroidCommand-AI and VictorSMS builds.",
    "not_supported": "Check that DroidCommand-AI reports the messaging worker capability.",
    "unavailable": "Review the phone's companion status.",
    "unknown": "No recognized messaging readiness was reported.",
}
_DRAFT_STATES = ("pending", "received", "declined", "submitted", "failed", "unknown")


def message_doctor(device, channel, api=call, output=print):
    """Report draft handoff readiness without creating, retrying, or sending a draft."""
    rows = api("GET", "/status")["devices"]
    selected = [d for d in rows if (d["id"] == device if device else d.get("state") == "paired")]
    if not selected:
        output("No matching paired phone. Run victor-fleet devices to check pairing.")
        return 2

    # The admin list is bounded to the latest 50 rows. Never print the remote
    # detail field, content hash, recipient counts, identifiers, or other raw rows.
    drafts = api("GET", "/drafts")
    channels = (channel,) if channel else ("sms", "email")
    ready = True
    for dev in selected:
        output(dev["id"])
        for ch in channels:
            feat = (dev.get("features") or {}).get("messaging_" + ch) or {}
            state = feat.get("state")
            if dev.get("state") != "paired":
                state = "revoked"
            elif not dev.get("enabled"):
                state = "disabled"
            elif dev.get("paused"):
                state = "paused"
            elif not dev.get("connected"):
                state = "offline"
            if state not in _DRAFT_READINESS:
                state = "unknown"
            ready = ready and state == "ready"
            output(f"  {ch}: {state} — {_DRAFT_READINESS[state]}")
            counts = {k: 0 for k in _DRAFT_STATES}
            for row in drafts:
                if row.get("device_id") == dev["id"] and row.get("channel") == ch:
                    counts[row["state"] if row.get("state") in counts else "unknown"] += 1
            output("    Recent draft states: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    output("Counts use the latest 50 drafts fleet-wide. Submitted is not delivery confirmation.")
    return 0 if ready else 3


def cmd_message(a):
    if a.mcmd == "doctor": return message_doctor(a.device, a.channel)
    import base64, mimetypes
    if a.mcmd == "list": return show(call("GET", "/drafts"))
    if a.mcmd == "status": return show(call("GET", f"/drafts/{a.draft}"))
    if a.mcmd == "retry": return show(call("POST", f"/drafts/{a.draft}/retry"))
    body = a.body if a.body is not None else (open(a.body_file).read() if a.body_file else sys.stdin.read())
    channel = a.mcmd.split("-", 1)[1]
    draft = {"to": a.to, "body": body}
    if channel == "email":
        draft.update(cc=a.cc, bcc=a.bcc, subject=a.subject)
        if a.account: draft["account_hint"] = a.account
        if a.attach:
            draft["attachments"] = [{"name": os.path.basename(p), "mime": mimetypes.guess_type(p)[0] or "application/octet-stream",
                                     "data_b64": base64.b64encode(open(p, "rb").read()).decode()} for p in a.attach]
    r = call("POST", "/drafts", {"device": a.device, "channel": channel, "draft": draft, "origin": "victorlinux:" + (os.environ.get("USER") or "owner")})
    print("Draft handed to the phone for review. Nothing is sent until its owner taps Send there.", file=sys.stderr)
    show(r)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="victor-fleet", description="VictorLinux fleet coordinator control")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sv = sp.add_parser("serve", help="run the coordinator in the foreground")
    sv.add_argument("--default-deny-inference", action="store_true",
                    help="deny inference.run on devices with no model-link policy (off by default; persisted)")
    sp.add_parser("start", help="start the coordinator in the background as the current (unprivileged) user")
    sp.add_parser("stop", help="stop the coordinator (SIGTERM; in-flight state is already durable)")
    sp.add_parser("status")
    lg = sp.add_parser("logs"); lg.add_argument("-n", type=int, default=100); lg.add_argument("--file", action="store_true", help="tail the process log instead of the audit events")
    pr = sp.add_parser("pair", help="create a single-use pairing payload"); pr.add_argument("--ttl", type=int, default=600); pr.add_argument("--label")
    sp.add_parser("devices")
    clients = sp.add_parser("clients", help="manage scoped proposal credentials locally")
    csp = clients.add_subparsers(dest="client_action", required=True)
    issue = csp.add_parser("create"); issue.add_argument("name"); issue.add_argument("project")
    issue.add_argument("--op", action="append", required=True, help="allowed phone operation (repeatable)")
    csp.add_parser("list")
    revoke = csp.add_parser("revoke"); revoke.add_argument("client_id")
    vr = sp.add_parser("victorroute", help="preview eligible fleet models for one app and task")
    vr.add_argument("benchmarks", help="local benchmark JSON file or - for stdin")
    ml = sp.add_parser("model-link", help="per-device allowlist and rate limit for inference.run")
    mlp = ml.add_subparsers(dest="ml", required=True)
    mlp.add_parser("list")
    mls = mlp.add_parser("set")
    mls.add_argument("device")
    mls.add_argument("--models", required=True, help="*, none, or comma-separated aliases such as victor-local")
    mls.add_argument("--rpm", type=int, default=60, help="requests per minute (0 = no limit)")
    for _name in ("pause", "resume", "clear"):
        _p = mlp.add_parser(_name)
        _p.add_argument("device")
    mld = mlp.add_parser("default-deny", help="fleet-wide inference.run default-deny (off keeps NULL policies permissive)")
    mld.add_argument("mode", choices=("on", "off", "status"))
    dr = sp.add_parser("doctor", help="read-only VictorSuite terminal/one-shot readiness check for paired phones")
    dr.add_argument("--device", help="check one paired phone ID; defaults to every paired phone")
    hl = sp.add_parser("health", help="inspect cached opt-in device health, sample age, freshness and pin state")
    hl.add_argument("--device", help="inspect one paired phone ID; defaults to every enrolled device")
    hl.add_argument("--json", action="store_true", help="print the raw health snapshot")
    rc = sp.add_parser("recommend", help="read-only placement advice for local_inference, automation, rest or maintenance")
    rc.add_argument("workload", choices=("local_inference", "automation", "rest", "maintenance"))
    rc.add_argument("--model", help="require this model name for local_inference")
    rc.add_argument("--min-memory-mb", type=int, help="require at least this many MiB of available memory")
    rc.add_argument("--json", action="store_true", help="print the raw recommendation")
    pn = sp.add_parser("pin", help="prefer this paired device for placement recommendations when it is eligible")
    pn.add_argument("device")
    up = sp.add_parser("unpin", help="clear the owner placement pin")
    up.add_argument("--clear", action="store_true", help="clear the pin (same as unpin with no extra flags)")
    for n in ("pause", "resume", "enable", "disable", "revoke", "unpair"):
        x = sp.add_parser(n); x.add_argument("device")
    cf = sp.add_parser("config", help="show or change coordinator settings (restart to apply)")
    cf.add_argument("--enable-network", metavar="ADDR", help="serve on this explicit LAN/VPN address instead of loopback")
    cf.add_argument("--disable-network", action="store_true"); cf.add_argument("--port", type=int)
    cf.add_argument("--max-devices", choices=(4, 5), type=int,
                    help="paired worker limit, 4 by default or 5 for four phones and a PC. Does not revoke existing workers")
    cf.add_argument("--plan-approval", choices=["on", "off"])
    cf.add_argument("--share-plan", choices=["on", "off"], help="let phones see the plan's job list so their owner can approve a reviewed batch once (default off)")
    cf.add_argument("--default-deny-inference", choices=["on", "off"],
                    help="deny inference.run unless a device has an explicit model-link policy (restart to apply; default off)")
    sb = sp.add_parser("submit", help="submit a plan (JSON file or - for stdin)"); sb.add_argument("file"); sb.add_argument("--approve", action="store_true")
    pl = sp.add_parser("plans"); rv = sp.add_parser("review"); rv.add_argument("plan")
    ap_ = sp.add_parser("approve"); ap_.add_argument("plan")
    jb = sp.add_parser("jobs"); jb.add_argument("--plan")
    cn = sp.add_parser("cancel"); cn.add_argument("target", help="job id or plan id")
    rp = sp.add_parser("report"); rp.add_argument("plan")
    wf = sp.add_parser("workflow", help="build and submit a built-in workflow")
    wsp = wf.add_subparsers(dest="wf", required=True)
    bh = wsp.add_parser("batch-hash"); bh.add_argument("--root", required=True); bh.add_argument("--shards", type=int, default=4); bh.add_argument("--device", action="append")
    ak = wsp.add_parser("apk-test"); ak.add_argument("--root", required=True); ak.add_argument("--apk", required=True); ak.add_argument("--package", required=True); ak.add_argument("--device", required=True)
    ck = wsp.add_parser("checksum", help="propose one selected file for a named Linux worker")
    ck.add_argument("--file", required=True); ck.add_argument("--device", required=True)
    tk = wsp.add_parser("tasker", help="ask one paired phone to run a VictorTasker workflow its owner offered (the owner approves on the phone)")
    tk.add_argument("--device", required=True); tk.add_argument("--workflow-id", required=True)
    tk.add_argument("--deadline-s", type=int, help="give up if not finished in this many seconds (default: no deadline)")
    hd = wsp.add_parser("handoff"); hd.add_argument("--op-a", required=True); hd.add_argument("--op-b", required=True)
    hd.add_argument("--args-a", default="{}"); hd.add_argument("--args-b", default="{}"); hd.add_argument("--device-a"); hd.add_argument("--device-b")
    tm = sp.add_parser("terminal", help="open a terminal on a paired phone (VictorSuite on the phone owns the shell; its owner must approve)")
    tm.add_argument("device"); tm.add_argument("--privileged", action="store_true", help="request a root shell (needs the phone's separate privileged grant)")
    ex = sp.add_parser("exec", help="run ONE command on a paired phone through VictorSuite and print its real output and exit status")
    ex.add_argument("device"); ex.add_argument("--privileged", action="store_true"); ex.add_argument("--shell", help="command line as one string"); ex.add_argument("argv", nargs="*", help="command and arguments (after --)")
    vf = sp.add_parser("verify-shell", help="request a harmless owner-approved command and verify real stdout and exit code")
    vf.add_argument("device"); vf.set_defaults(privileged=False)
    ts = sp.add_parser("terminals", help="list terminal sessions"); tc = sp.add_parser("terminal-close"); tc.add_argument("session")
    mi = sp.add_parser("mic", help="hand a phone-microphone offer to a paired phone over the authenticated fleet channel")
    misp = mi.add_subparsers(dest="micmd", required=True)
    mo = misp.add_parser("offer"); mo.add_argument("device"); mo.add_argument("--offer-file", help="file holding the vmic1 line (default: stdin)")
    mo.add_argument("--pc-name")
    misp.add_parser("list"); mis = misp.add_parser("status"); mis.add_argument("offer_id")
    wp = sp.add_parser("wipe", help="signed remote wipe of a lost phone's Island, or of a rooted phone (the phone must have it turned on)")
    wsp = wp.add_subparsers(dest="wcmd", required=True)
    wi = wsp.add_parser("island", help="erase Island on a paired phone"); wi.add_argument("device")
    wi.add_argument("--confirm", required=True, help="repeat the device id")
    wi.add_argument("--days", type=int, help="how long the phone may still pick it up (1 to 30, default 7)")
    wph = wsp.add_parser("phone", help="factory-reset a paired rooted phone (whole-phone wipe on in DroidCommand)"); wph.add_argument("device")
    wph.add_argument("--confirm", required=True, help="repeat the device id")
    wph.add_argument("--erase-everything", action="store_true", help="required: this erases everything on the phone")
    wph.add_argument("--days", type=int, help="how long the phone may still pick it up (1 to 30, default 7)")
    wsp.add_parser("list"); wst = wsp.add_parser("status"); wst.add_argument("wipe_id")
    wc = wsp.add_parser("cancel", help="cancel a wipe the phone has not picked up yet"); wc.add_argument("wipe_id")
    ms = sp.add_parser("message", help="prepare an SMS/email draft and hand it to VictorSMS on a phone for the owner to review")
    msp = ms.add_subparsers(dest="mcmd", required=True)
    for ch in ("sms", "email"):
        d = msp.add_parser("draft-" + ch); d.add_argument("device"); d.add_argument("--to", action="append", required=True)
        d.add_argument("--body"); d.add_argument("--body-file")
        if ch == "email":
            d.add_argument("--cc", action="append", default=[]); d.add_argument("--bcc", action="append", default=[]); d.add_argument("--subject", default="")
            d.add_argument("--account", help="sending account hint; the phone's owner picks the identity"); d.add_argument("--attach", action="append", default=[])
    md = msp.add_parser("doctor", help="check pairing, live draft handoff grants, and recent review states without sending")
    md.add_argument("--device", help="check one device ID; defaults to paired phones")
    md.add_argument("--channel", choices=("sms", "email"), help="check one channel; defaults to both")
    mst = msp.add_parser("status"); mst.add_argument("draft"); msp.add_parser("list"); mre = msp.add_parser("retry"); mre.add_argument("draft")
    a = ap.parse_args(argv)

    if a.cmd == "serve": return serve(a)
    if a.cmd == "start": return start_bg()
    if a.cmd == "stop": return stop_bg()
    if a.cmd == "status":
        if not running_pid() and not os.path.exists(sock_path()):
            show({"running": False, "persistence": persistence.resolve()}); return
        show(call("GET", "/status"))
    elif a.cmd == "logs" and a.file:
        try: print("".join(open(os.path.join(data_dir(), "coordinator.log"), errors="replace").readlines()[-a.n:]), end="")
        except OSError: print("no process log yet")
    elif a.cmd == "logs": show(call("GET", f"/events?n={a.n}"))
    elif a.cmd == "pair": show(call("POST", "/pair", {"ttl_s": a.ttl, "label": a.label}))
    elif a.cmd == "clients":
        if a.client_action == "create":
            print("Credential shown once. Store it securely; do not paste it into a model prompt.", file=sys.stderr)
            show(call("POST", "/clients", {"name": a.name, "project": a.project, "operations": a.op}))
        elif a.client_action == "list": show(call("GET", "/clients"))
        else: show(call("POST", f"/clients/{a.client_id}/revoke"))
    elif a.cmd == "devices":
        rows = call("GET", "/status")["devices"]
        show(rows) if not os.environ.get("VICTOR_FLEET_BRIEF") else print_features(rows)
    elif a.cmd == "victorroute":
        try:
            if a.benchmarks == "-":
                spec = json.load(sys.stdin)
            else:
                with open(a.benchmarks, encoding="utf-8") as stream:
                    spec = json.load(stream)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"Cannot read VictorRoute benchmarks: {exc}")
        show(call("POST", "/victorroute", spec))
    elif a.cmd == "model-link":
        if a.ml == "list":
            show(call("GET", "/model-link"))
        elif a.ml == "set":
            try:
                models = model_aliases(a.models)
            except ValueError as exc:
                print("ERROR: %s" % exc, file=sys.stderr)
                sys.exit(2)
            show(call("POST", "/devices/%s/model-link" % a.device, {"models": models, "rpm": a.rpm}))
        elif a.ml == "pause":
            show(call("POST", "/devices/%s/model-link" % a.device, {"paused": True}))
        elif a.ml == "resume":
            show(call("POST", "/devices/%s/model-link" % a.device, {"paused": False}))
        elif a.ml == "default-deny":
            if a.mode == "status":
                show(call("GET", "/model-link/default-deny"))
            else:
                show(call("POST", "/model-link/default-deny", {"enabled": a.mode == "on"}))
        else:
            show(call("POST", "/devices/%s/model-link" % a.device, {"clear": True}))
    elif a.cmd == "doctor":
        return terminal_doctor(call("GET", "/status")["devices"], a.device)
    elif a.cmd == "health":
        path = "/health" + (f"?device={a.device}" if a.device else "")
        data = call("GET", path)
        if a.json:
            show(data); return
        print(f"ttl_s={data['ttl_s']}  pin={data['pin'] or '-'}")
        if not data["devices"]:
            print("No enrolled devices.")
            return
        for d in data["devices"]:
            summary = d.get("summary") or {}
            freshness = "fresh" if d.get("fresh") else ("stale" if d.get("stale") else "none")
            print(f"{d['id']}  {d['name']}  state={d['state']}  online={d['online']}  opt_in={d['health_opt_in']}  "
                  f"pinned={d['pinned']}  freshness={freshness}  sample_age_seconds={d.get('sample_age_seconds')}")
            if summary:
                print(f"    battery_pct={summary.get('battery_pct')}  charging={summary.get('charging')}  "
                      f"thermal_status={summary.get('thermal_status')}  available_memory_bytes={summary.get('available_memory_bytes')}  "
                      f"queued_work={summary.get('queued_work')}  models_available={summary.get('models_available')}")
            elif d.get("health_opt_in"):
                print("    opted in, no cached health summary")
            else:
                print("    no health summary (older client or not opted in)")
    elif a.cmd == "recommend":
        body = {"workload": a.workload}
        if a.model:
            body["model"] = a.model
        if a.min_memory_mb is not None:
            if a.min_memory_mb < 0:
                print("ERROR: --min-memory-mb must be >= 0", file=sys.stderr); sys.exit(2)
            body["min_memory_mb"] = a.min_memory_mb
        data = call("POST", "/recommend", body)
        if a.json:
            show(data); return
        print(data["explanation"])
        if data.get("chosen"):
            print(f"chosen: {data['chosen']} ({data.get('chosen_name')})")
            print("ranked: " + (", ".join(data.get("ranked") or []) or "-"))
        else:
            print("chosen: none (work deferred)")
            print(data.get("standalone_pc") or "")
        if data.get("pin", {}).get("device_id"):
            pin = data["pin"]
            print(f"pin: {pin['device_id']}  satisfied={pin['satisfied']}" + (f"  {pin['reason']}" if pin.get("reason") else ""))
        for entry in data.get("devices") or []:
            if entry.get("reasons"):
                print(f"  {entry['id']}: excluded ({'; '.join(entry['reasons'])})")
        print("Recommendations are read-only advice; dispatch stays with the coordinator and job approvals.")
    elif a.cmd == "pin":
        show(call("POST", "/pin", {"device": a.device}))
    elif a.cmd == "unpin":
        show(call("POST", "/unpin", {}))
    elif a.cmd == "terminals": show(call("GET", "/terminal"))
    elif a.cmd == "terminal-close": show(call("POST", f"/terminal/{a.session}/close"))
    elif a.cmd == "terminal": sys.exit(cmd_terminal(a))
    elif a.cmd == "exec": sys.exit(cmd_exec(a))
    elif a.cmd == "verify-shell": return cmd_verify_shell(a)
    elif a.cmd == "message": return cmd_message(a)
    elif a.cmd == "mic": return cmd_mic(a)
    elif a.cmd == "wipe": sys.exit(cmd_wipe(a))
    elif a.cmd in ("pause", "resume", "enable", "disable", "revoke", "unpair"): show(call("POST", f"/devices/{a.device}/{a.cmd}"))
    elif a.cmd == "config":
        from .server import load_config, save_config
        d = os.environ.get("VICTOR_FLEET_DIR") or persistence.resolve()["path"]
        c = load_config(d)
        if a.enable_network: c.update(network_enabled=True, bind=a.enable_network)
        if a.disable_network: c.update(network_enabled=False)
        if a.port: c["port"] = a.port
        if a.max_devices is not None: c["max_devices"] = a.max_devices
        if a.plan_approval: c["plan_approval"] = a.plan_approval == "on"
        if a.share_plan: c["share_plan_with_phones"] = a.share_plan == "on"
        if a.default_deny_inference: c["default_deny_inference"] = a.default_deny_inference == "on"
        if a.enable_network or a.disable_network or a.port or a.plan_approval or a.share_plan or a.default_deny_inference or a.max_devices is not None: save_config(d, c)
        show(c)
    elif a.cmd == "submit":
        spec = json.load(sys.stdin if a.file == "-" else open(a.file)); show(call("POST", "/plans", {"spec": spec, "auto_approve": a.approve or None}))
    elif a.cmd == "plans": show(call("GET", "/plans"))
    elif a.cmd == "review": show(call("GET", f"/plans/{a.plan}/review"))
    elif a.cmd == "approve": show(call("POST", f"/plans/{a.plan}/approve"))
    elif a.cmd == "jobs": show(call("GET", "/jobs" + (f"?plan={a.plan}" if a.plan else "")))
    elif a.cmd == "cancel": show(call("POST", f"/plans/{a.target}/cancel") if a.target.startswith("plan-") and "." not in a.target else call("POST", f"/jobs/{a.target}/cancel"))
    elif a.cmd == "report": show(call("GET", f"/plans/{a.plan}/report"))
    elif a.cmd == "workflow":
        from . import workflows
        if a.wf == "checksum":
            try: spec = workflows.owner_checksum_plan(a.file, a.device)
            except ValueError as e: print(f"ERROR: {e}", file=sys.stderr); return 2
            show(call("POST", "/plans", {"spec": spec, "auto_approve": False}))
            return
        if a.wf == "tasker":
            try: spec = workflows.tasker_workflow_plan(a.workflow_id, a.device, a.deadline_s)
            except ValueError as e: print(f"ERROR: {e}", file=sys.stderr); return 2
            show(call("POST", "/plans", {"spec": spec, "auto_approve": False}))
            return
        if a.wf == "batch-hash":
            root = os.path.realpath(a.root)
            files = sorted(os.path.relpath(os.path.join(dp, f), root) for dp, _, fs in os.walk(root) for f in fs if os.path.isfile(os.path.join(dp, f)) and not os.path.islink(os.path.join(dp, f)))
            spec = workflows.batch_hash_plan(root, files, a.shards, a.device)
        elif a.wf == "apk-test":
            devs = {d["id"]: d for d in call("GET", "/status")["devices"]}
            if a.device not in devs: print("ERROR: unknown device", file=sys.stderr); sys.exit(2)
            caps = dict(devs[a.device]["capabilities"], _device_id=a.device)
            try: spec = workflows.apk_test_plan(os.path.realpath(a.root), a.apk, a.package, caps)
            except ValueError as e: print(f"ERROR: {e}", file=sys.stderr); sys.exit(2)
        else:
            spec = workflows.handoff_plan(a.op_a, json.loads(a.args_a), a.op_b, json.loads(a.args_b), device_a=a.device_a, device_b=a.device_b)
        show(call("POST", "/plans", {"spec": spec}))


if __name__ == "__main__":
    sys.exit(main() or 0)
