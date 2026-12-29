"""Router tab (Tk): your OpenWrt router's status, and optional safe on/off changes, through `victor-router`.

Status only reads. A change (Wi-Fi radio, Wi-Fi network or VPN interface on/off) is asked first, and the router undoes it
by itself after 2 minutes unless Keep is pressed."""
import json
import subprocess
import threading
import time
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
    ttk.Label(f, text="ROUTER", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(f, wraplength=860, text="Shows your OpenWrt router's status: internet link, Wi-Fi and connected devices. "
              "Status only reads. Make the router account once with the router steps below. Safe changes, further "
              "down, are optional and need one more router step.").pack(anchor="w")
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
                     ("Router steps", lambda: app.bg(lambda: call("acl", "--changes"), show, "...")),
                     ("Forget router", lambda: app.bg(lambda: call("forget"), show, "..."))):
        ttk.Button(bar, text=text, command=fn).pack(side="left", padx=2)

    build_changes(app, f)


def build_changes(app, f):
    """Safe changes: pick a switch, confirm, then Keep or Undo within the router's 2-minute window."""
    box = ttk.Frame(f)
    box.pack(fill="x", pady=(8, 0))
    ttk.Label(box, text="SAFE CHANGES (OPTIONAL)", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(box, wraplength=860, text="Turn a Wi-Fi radio, a Wi-Fi network or a VPN on the router on or off. The router "
              "undoes each change by itself after 2 minutes unless you press Keep, so a change that cuts this PC off "
              "comes back on its own. LAN, WAN and firewall settings are never changed. Needs https:// and the change "
              "step in Router steps.").pack(anchor="w")
    lst = tk.Listbox(box, height=6, width=90, exportselection=False)
    lst.pack(anchor="w", fill="x", pady=4)
    state = {"switches": [], "deadline": None, "tick": None}
    waiting = tk.StringVar(value="")
    ttk.Label(box, textvariable=waiting, wraplength=860).pack(anchor="w")
    row = ttk.Frame(box)
    row.pack(fill="x")

    def fill(r):
        state["switches"] = r.get("switches") or []
        lst.delete(0, "end")
        for s in state["switches"]:
            lst.insert("end", f"{'ON ' if s['on'] else 'OFF'}  {s['label']}" + (f"  ({s['note']})" if s.get("note") else ""))
        if not state["switches"]:
            lst.insert("end", "No Wi-Fi radio, Wi-Fi network or VPN interface found.")
        set_pending(r.get("pending"))

    def set_pending(p):
        if state["tick"]:
            f.after_cancel(state["tick"])
            state["tick"] = None
        if not p or p.get("seconds_left", 0) <= 0:
            state["deadline"] = None
            waiting.set("")
            keep_b.state(["disabled"]); undo_b.state(["disabled"])
            on_b.state(["!disabled"]); off_b.state(["!disabled"])
            return
        state["deadline"] = time.monotonic() + p["seconds_left"]
        state["pending"] = p
        keep_b.state(["!disabled"]); undo_b.state(["!disabled"])
        on_b.state(["disabled"]); off_b.state(["disabled"])
        tick()

    def tick():
        left = int(round(state["deadline"] - time.monotonic())) if state["deadline"] else 0
        p = state.get("pending") or {}
        if left <= 0:
            set_pending(None)
            waiting.set("The 2 minutes are over. If you did not press Keep, the router has put the old setting back. "
                        "Press Show switches to see it.")
            return
        waiting.set(f"Waiting: turn {'on' if p.get('on') else 'off'} {p.get('label', '')}. The router undoes it in "
                    f"{left} s unless you press Keep." + (" VictorLinux could not tell whether the router took it."
                                                         if p.get("uncertain") else ""))
        state["tick"] = f.after(1000, tick)

    def selected():
        sel = lst.curselection()
        if not sel or sel[0] >= len(state["switches"]):
            messagebox.showerror("VictorLinux", "Press Show switches, then pick one in the list.")
            return None
        return state["switches"][sel[0]]

    def change(on):
        s = selected()
        if not s:
            return
        if s["on"] == on:
            messagebox.showinfo("VictorLinux", f"{s['label']} is already {'on' if on else 'off'}.")
            return
        warn = ""
        if not on and s["kind"] in ("wifi-radio", "wifi-net"):
            warn = ("\n\nIf this PC reaches the router over this Wi-Fi, it drops and you cannot press Keep. "
                    "The router then turns it back on by itself within 2 minutes.")
        if not messagebox.askyesno("Change the router?", f"Turn {'on' if on else 'off'} {s['label']}?\n\n"
                                   "The router undoes this by itself after 2 minutes unless you press Keep." + warn):
            return

        def done(r):
            app.out(out, r.get("message", "") + (("\n" + r["warning"]) if r.get("warning") else ""))
            set_pending(r.get("pending"))
        app.bg(lambda: call("change", s["id"], "on" if on else "off", "--yes", timeout=90), done, "changing the router...")

    def finish(cmd):
        def done(r):
            app.out(out, r.get("message", ""))
            set_pending(None)
            waiting.set(r.get("message", ""))
        app.bg(lambda: call(cmd), done, "asking the router...")

    for text, fn in (("Show switches", lambda: app.bg(lambda: call("switches"), fill, "reading the router...")),):
        ttk.Button(row, text=text, command=fn).pack(side="left", padx=2)
    on_b = ttk.Button(row, text="Turn on", command=lambda: change(True))
    off_b = ttk.Button(row, text="Turn off", command=lambda: change(False))
    keep_b = ttk.Button(row, text="Keep change", command=lambda: finish("keep"))
    undo_b = ttk.Button(row, text="Undo now", command=lambda: finish("undo"))
    for b in (on_b, off_b, keep_b, undo_b):
        b.pack(side="left", padx=2)
    out = app.mkout(box)
    set_pending(None)

    def check_waiting():
        """A change made earlier (or from the command line) may still be waiting. Quietly, so no error pops up."""
        try:
            p = call("pending", timeout=15).get("pending")
        except Exception:  # noqa: BLE001 - no router set up, or no data folder yet: nothing waits
            return
        try:
            f.after(0, lambda: set_pending(p))
        except RuntimeError:  # the window closed (or never opened) meanwhile
            pass
    # Started from inside the Tk main loop, like app.bg, so the answer can be handed back to it.
    f.after(500, lambda: threading.Thread(target=check_waiting, daemon=True).start())
