"""Router tab (Tk): read-only status of your OpenWrt router through `victor-router`. Nothing on the router is changed."""
import json
import subprocess
import tkinter as tk
from tkinter import messagebox, ttk

CLI = "/usr/local/bin/victor-router"


def call(*args, stdin="", timeout=60):
    r = subprocess.run([CLI, "--json", *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"victor-router failed ({r.returncode})")
    if isinstance(out, dict) and out.get("ok") is False:
        raise RuntimeError(out.get("error") or "victor-router failed")
    return out


def render(st):
    net = st["internet"]
    lines = [f"Router: {st['model'] or 'unknown model'}  ·  {st['firmware'] or 'unknown firmware'}",
             "Internet: " + ("up" if net["up"] else "DOWN") + (f"  ·  {net['address']}" if net["address"] else "")]
    lines += [f"Wi-Fi {w['ssid'] or w['device']}: {w['clients']} connected" for w in st["wifi"]]
    lines.append(f"Devices with an address from the router: {len(st['devices'])}")
    lines += [f"  {d['name'] or '(no name)':<24} {d['ip']:<16} {d['mac']}" for d in st["devices"][:50]]
    return "\n".join(lines)


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Router")
    ttk.Label(f, text="ROUTER (READ-ONLY)", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(f, wraplength=860, text="Shows your OpenWrt router's status: internet link, Wi-Fi and connected devices. "
              "VictorLinux uses a router account that can only read, and changes nothing on the router. "
              "Make that account once with the router steps below.").pack(anchor="w")
    url, user, pw = tk.StringVar(value="https://192.168.1.1"), tk.StringVar(value="victorlinux"), tk.StringVar()
    g = ttk.Frame(f)
    g.pack(fill="x", pady=6)
    for i, (label, var, show) in enumerate((("Router address", url, ""), ("Read-only user", user, ""), ("Password", pw, "•"))):
        ttk.Label(g, text=label).grid(row=i, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(g, textvariable=var, show=show, width=40).grid(row=i, column=1, sticky="w", pady=1)
    out = app.mkout(f)

    def show(r):
        if isinstance(r, dict) and r.get("status"):
            app.out(out, (r.get("message", "") + "\n" if r.get("message") else "") + render(r["status"]))
        elif isinstance(r, dict):
            app.out(out, r.get("steps") or r.get("message") or json.dumps(r, indent=2))

    def setup():
        if not pw.get():
            messagebox.showerror("VictorLinux", "Enter the read-only account's password.")
            return

        def confirm(r):
            fp = r.get("fingerprint")
            if fp and not messagebox.askyesno("Router certificate", "Router certificate SHA-256:\n\n" + fp +
                                              "\n\nDoes this match your router? (The router steps show how to check.)"):
                return
            secret = pw.get()
            pw.set("")
            args = ["setup", "--url", url.get(), "--user", user.get(), "--password-stdin"] + (["--fingerprint", fp] if fp else [])
            app.bg(lambda: call(*args, stdin=secret + "\n"), show, "checking the router...")
        app.bg(lambda: call("fingerprint", "--url", url.get()), confirm, "reading the router's certificate...")

    bar = ttk.Frame(f)
    bar.pack(fill="x", before=out)
    for text, fn in (("Save and check", setup), ("Refresh status", lambda: app.bg(lambda: call("status"), show, "reading the router...")),
                     ("Router steps", lambda: app.bg(lambda: call("acl"), show, "...")),
                     ("Forget router", lambda: app.bg(lambda: call("forget"), show, "..."))):
        ttk.Button(bar, text=text, command=fn).pack(side="left", padx=2)
