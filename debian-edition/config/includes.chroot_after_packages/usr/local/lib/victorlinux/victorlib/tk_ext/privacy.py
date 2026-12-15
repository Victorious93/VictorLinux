"""Privacy tab (Tk): offline proof through `victor-ctl netproof status`.

Tiles match the Arch web Control Center: Internet, Local network, Mesh, Inbound.
Fleet is its own table so it is not counted as internet. The background stays the
Control Center palette; this tab adds no light surface.
"""
from tkinter import ttk

import netproof


TILES = (("internet", "INTERNET"), ("lan", "LOCAL NETWORK"), ("mesh", "MESH"), ("inbound", "INBOUND"))


def build(app):
    frame = ttk.Frame(app.nb, padding=8)
    app.nb.add(frame, text="Privacy")
    ttk.Label(frame, text="OFFLINE PROOF", style="Eyebrow.TLabel").pack(anchor="w")
    title = ttk.Label(frame, text="Checking this PC.", style="Brand.TLabel", wraplength=860)
    title.pack(anchor="w", pady=(2, 0))
    lead = ttk.Label(frame, wraplength=860, text="Distinct destinations since boot. Loopback is ignored. "
                     "Local network, mesh, and fleet stay out of the internet count.")
    lead.pack(anchor="w", pady=(0, 8))
    strip = ttk.Frame(frame)
    strip.pack(fill="x")
    values = {}
    for index, (key, label) in enumerate(TILES):
        card = ttk.Frame(strip, style="Card.TFrame", padding=(12, 8))
        card.grid(row=0, column=index, sticky="nsew", padx=4, pady=4)
        strip.columnconfigure(index, weight=1, uniform="proof")
        ttk.Label(card, text=label, style="TileKey.TLabel").pack(anchor="w")
        value, sub = ttk.Label(card, text="…", style="TileVal.TLabel"), ttk.Label(card, text="", style="TileSub.TLabel", wraplength=160)
        value.pack(anchor="w")
        sub.pack(anchor="w")
        values[key] = (value, sub)
    bar = ttk.Frame(frame)
    bar.pack(fill="x", pady=6)
    out = app.mkout(frame)

    def show(report):
        if not isinstance(report, dict):
            app.out(out, str(report))
            return
        unknown = report.get("verdict") == "unknown"
        counts = report.get("counts") or {}
        title.configure(text=report.get("verdict_text") or "Offline is not proven yet.")
        lead.configure(text=report.get("monitor_detail") or "")
        public = report.get("public_inbound") or 0
        subs = {
            "internet": f"outbound · {public} public inbound" if public else "outbound",
            "lan": "LAN and link-local",
            "mesh": "Tailscale ranges",
            "inbound": "includes public addresses" if public else "new attempts",
        }
        for key, (value, sub) in values.items():
            number = "—" if unknown else str(counts.get(key, 0))
            value.configure(text=number)
            sub.configure(text=subs[key])
        app.out(out, netproof.render_text(report))

    def refresh():
        app.bg(lambda: app.ctl("netproof", "status", timeout=30), show, "reading proof...")

    ttk.Button(bar, text="Refresh", style="Accent.TButton", command=refresh).pack(side="left")
    app.after(900, refresh)
