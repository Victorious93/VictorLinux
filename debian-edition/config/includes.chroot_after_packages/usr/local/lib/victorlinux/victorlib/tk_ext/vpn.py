"""VPN tab (Tk): connect to a WireGuard VPN you run elsewhere (your Pi, a phone, a server) through `victor-vpn`.

Import a config file or a picture of the server's QR code. Importing asks for the owner password; nothing connects by
itself. The private key goes straight to NetworkManager's root-only store and is never shown here.
"""
import json
import subprocess
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

CLI = "/usr/local/bin/victor-vpn"


def call(*args, stdin="", timeout=200):
    r = subprocess.run([CLI, "--json", *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"victor-vpn failed ({r.returncode})")
    if isinstance(out, dict) and out.get("ok") is False:
        raise RuntimeError(out.get("error") or "victor-vpn failed")
    return out


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="VPN")
    ttk.Label(f, text="VPN", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(f, wraplength=860, text="Connect to a WireGuard VPN you run on your Pi, a phone or a server. Export a config "
              "(.conf) or show its QR code on the server, then import it here. Importing asks for your owner password. "
              "Nothing connects by itself.").pack(anchor="w")
    name = tk.StringVar(value="pi")
    row = ttk.Frame(f)
    row.pack(fill="x", pady=6)
    ttk.Label(row, text="Name").pack(side="left", padx=(0, 6))
    ttk.Entry(row, textvariable=name, width=14).pack(side="left")
    out = app.mkout(f)
    pick = tk.StringVar()
    box = ttk.Combobox(f, textvariable=pick, state="readonly", width=40)

    def show(r):
        vpns = r.get("vpns", []) if isinstance(r, dict) else []
        box["values"] = [v["name"] for v in vpns]
        if vpns and pick.get() not in box["values"]:
            pick.set(vpns[0]["name"])
        app.out(out, "\n".join(f"{v['name']}: {'connected' if v['active'] else 'off'}" for v in vpns) or "No VPNs yet.")

    def refresh():
        app.bg(lambda: call("list"), show, "reading VPNs...")

    def done(r):
        lines = [r.get("message", "")] if isinstance(r, dict) else [str(r)]
        s = r.get("summary") if isinstance(r, dict) else None
        if s and any(p.get("full_tunnel") for p in s.get("peers", [])):
            lines.append("While connected, this VPN carries ALL internet traffic.")
        app.out(out, "\n".join(lines))
        app.after(300, refresh)

    def do_import(qr):
        kinds = [("Pictures", "*.png *.jpg *.jpeg *.webp")] if qr else [("WireGuard config", "*.conf"), ("All files", "*")]
        path = filedialog.askopenfilename(parent=app, title="Choose the QR picture" if qr else "Choose the config", filetypes=kinds)
        if not path:
            return
        pw = simpledialog.askstring("Import VPN", "Owner password (leave empty if you have not set one):", show="*", parent=app)
        if pw is None:
            return
        verb = "import-qr" if qr else "import"
        app.bg(lambda: call(verb, path, "--name", name.get(), "--password-stdin", stdin=pw + "\n"), done, "importing the VPN...")

    def act(verb):
        if pick.get():
            app.bg(lambda: call(verb, pick.get()), done, {"up": "connecting...", "down": "disconnecting...", "remove": "removing..."}[verb])

    ttk.Button(row, text="Import config file…", command=lambda: do_import(False)).pack(side="left", padx=4)
    ttk.Button(row, text="Import QR picture…", command=lambda: do_import(True)).pack(side="left", padx=2)
    box.pack(anchor="w", pady=(4, 2), before=out)
    bar = ttk.Frame(f)
    bar.pack(fill="x", before=out)
    for text, verb in (("Connect", "up"), ("Disconnect", "down"), ("Remove", "remove")):
        ttk.Button(bar, text=text, command=lambda v=verb: act(v)).pack(side="left", padx=2)
    ttk.Button(bar, text="Refresh", command=refresh).pack(side="left", padx=2)
    app.after(1000, refresh)
