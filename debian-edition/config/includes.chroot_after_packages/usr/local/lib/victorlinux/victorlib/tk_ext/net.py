"""Offline proof tab (Tk): victor-ctl net - what left this PC since boot, counted by the kernel.

Read-only. Refreshes every few seconds while the tab is open. Never shows a comforting zero when the monitor is not running."""
import tkinter as tk
from tkinter import ttk

from .. import netproof

COLORS = {"clean": "#00e5ff", "traffic": "#ff2bd6", "unknown": "#ffc857"}   # brand cyan / magenta, amber for "cannot tell"
CARD = "#111727"


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Offline proof")
    ttk.Label(f, wraplength=860, text="A live count of connection attempts since boot, taken by the kernel and listed by destination, "
              "program, user and time. Loopback never counts. Reading this tab makes no network connection.").pack(anchor="w")
    st = ttk.Style()
    for k, c in COLORS.items():
        st.configure(f"NetProof{k}.TLabel", background=CARD, foreground=c, font=("TkDefaultFont", 15, "bold"), padding=(12, 8))
    head = ttk.Label(f, text="Reading the counters...", style="NetProofunknown.TLabel", wraplength=860)
    head.pack(fill="x", pady=6)
    out = app.mkout(f)
    bar = ttk.Frame(f); bar.pack(fill="x", before=out)

    def show(s):
        head.configure(text=s["headline"] or "...", style="NetProof%s.TLabel" % (s["verdict"] if s["status"] == "ok" else "unknown"))
        app.out(out, netproof.render_text(s))

    def refresh(auto=False):
        if auto and app.nb.select() != str(f):
            return
        app.bg(lambda: app.ctl("--json", "net", timeout=30), show, "reading counters...")

    def tick():
        refresh(auto=True)
        app.after(5000, tick)

    ttk.Button(bar, text="Refresh now", style="Accent.TButton", command=refresh).pack(side="left", padx=2)
    app.after(900, tick)
