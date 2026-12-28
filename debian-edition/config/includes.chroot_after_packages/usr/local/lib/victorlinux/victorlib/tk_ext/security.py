"""Security tab (Tk): VictorLinux's security switches through `victor-security`.

Every switch is on by default. Turning one off asks for the owner password (when one is set); turning one on does not.
"""
import json
import subprocess
import tkinter as tk
from tkinter import simpledialog, ttk

CLI = "/usr/local/bin/victor-security"


def call(*args, password=None, timeout=180):
    data = (password + "\n") if password is not None else ""
    r = subprocess.run([CLI, "--json", *args], input=data, capture_output=True, text=True, timeout=timeout)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"victor-security failed ({r.returncode})")
    if isinstance(out, dict) and out.get("ok") is False:
        raise RuntimeError(out.get("error") or "victor-security failed")
    return out


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Security")
    ttk.Label(f, text="SECURITY", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(f, wraplength=860, text="These protections are on by default. Turning one off asks for your owner password. "
              "The firewall (inbound blocked) and the encrypted data drive are on the Remote access and Storage tabs.").pack(anchor="w")
    rows = ttk.Frame(f)
    rows.pack(fill="x", pady=6)
    out = app.mkout(f)
    widgets = {}

    def show(items):
        for child in rows.winfo_children():
            child.destroy()
        widgets.clear()
        for i, it in enumerate(items):
            card = ttk.Frame(rows, style="Card.TFrame", padding=(12, 8))
            card.grid(row=i, column=0, sticky="ew", pady=3)
            rows.columnconfigure(0, weight=1)
            ttk.Label(card, text=it["title"].upper(), style="TileKey.TLabel").grid(row=0, column=0, sticky="w")
            ttk.Label(card, text=it["detail"], style="TileSub.TLabel", wraplength=600).grid(row=1, column=0, sticky="w")
            ttk.Label(card, text=it["about"], wraplength=600).grid(row=2, column=0, sticky="w")
            if it["on"] is None:
                continue
            word = "Turn off" if it["on"] else "Turn on"
            ttk.Button(card, text=word, style="TButton" if it["on"] else "Accent.TButton",
                       command=lambda fid=it["id"], on=it["on"]: toggle(fid, not on)).grid(row=0, column=1, rowspan=3, padx=8)
            card.columnconfigure(0, weight=1)
            widgets[it["id"]] = card
        app.out(out, "\n".join(f"{it['title']}: {it['detail']}" for it in items))

    def refresh():
        app.bg(lambda: call("status"), show, "reading security switches...")

    def toggle(fid, on):
        password = None
        if not on:
            password = simpledialog.askstring("Turn off a protection", "Owner password (leave empty if you have not set one):",
                                              show="*", parent=app)
            if password is None:
                return
        def done(r):
            app.out(out, r.get("message", "") if isinstance(r, dict) else str(r))
            app.after(300, refresh)
        args = ("on", fid) if on else ("off", fid, "--password-stdin")
        app.bg(lambda: call(*args, password=password), done, "changing a security switch...")

    bar = ttk.Frame(f)
    bar.pack(fill="x")
    ttk.Button(bar, text="Refresh", command=refresh).pack(side="left", padx=2)
    app.after(900, refresh)
