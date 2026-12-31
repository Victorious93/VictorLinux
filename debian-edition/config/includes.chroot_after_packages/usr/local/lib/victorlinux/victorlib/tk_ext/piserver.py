"""Pi servers tab (Tk): make a Raspberry Pi SD card that sets itself up as a WireGuard VPN and/or Headscale server.

The work is done by Victorious Flash (signature and SHA-256 checks, typed card name, read-back, setup files). This
tab opens it in Pi server mode, controls the "new SD card" prompt, and lists the Pi servers this PC has keys for.
The WireGuard configs it lists can be imported in the VPN tab.
"""
import sys
import tkinter as tk
from tkinter import messagebox, ttk

sys.path.insert(0, "/usr/local/lib/victorlinux")
import victorpiserver as vp  # noqa: E402

NO_FLASH = ("Victorious Flash is not installed on this PC. It does the writing and the checks. Get it from "
            f"{vp.FLASH_PAGE} (desktop .deb), then press the button again.")


def status_text():
    flash = vp.find_flash()
    lines = [f"Victorious Flash: {'installed (' + flash + ')' if flash else 'not installed'}"]
    links = vp.usb_links()
    lines.append("Raspberry Pi on a USB cable: " + (", ".join(links) if links else "none plugged in"))
    found = vp.servers()
    if not found:
        lines.append("No Pi servers made on this PC yet.")
    for s in found:
        lines.append(f"\n{s['name']}  (keys in {s['folder']})")
        if s["wireguard_configs"]:
            lines += [f"  WireGuard config: {c}" for c in s["wireguard_configs"]]
            lines.append("  Import one in the VPN tab to connect this PC through the Pi.")
        else:
            lines.append("  No WireGuard configs yet: after the Pi's first boot, press \"Get the device configs\" in Victorious Flash.")
    return "\n".join(lines)


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Pi servers")
    ttk.Label(f, text="PI SERVERS", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(f, wraplength=860, text="Turn a Raspberry Pi (5, 4, 3 or Zero 2 W) into your own WireGuard VPN server, "
              "Headscale server, or both. Put an SD card in this PC, press the button, and Victorious Flash writes "
              "Raspberry Pi OS with setup files. Put the card in the Pi and power it on: it sets itself up on first boot. "
              "The Pi makes its own WireGuard key; your device keys stay on this PC.\n"
              "RustDesk server on a Pi Zero: your own remote-desktop server on a Pi Zero (it needs a USB Ethernet or "
              "Wi-Fi adapter for its network). Needs a Victorious Flash new enough to offer it.").pack(anchor="w")
    out = app.mkout(f)

    def refresh():
        app.out(out, status_text())

    def start(rustdesk_zero=False):
        cards = vp.list_cards()
        if not vp.launch(cards[0]["path"] if len(cards) == 1 else None, rustdesk_zero=rustdesk_zero):
            messagebox.showinfo("Pi servers", NO_FLASH, parent=app)
        app.after(1500, refresh)

    def usb():
        links = vp.usb_links()
        if not links:
            messagebox.showinfo("Pi servers", "No Raspberry Pi is plugged in by USB cable. Use the Pi's USB-C port (Pi 4, Pi 5) "
                                "or the micro-USB port next to HDMI (Pi Zero). Cards made by Victorious Flash have USB gadget "
                                "mode on unless it was turned off.", parent=app)
            return
        ok, msg = vp.finish_over_usb(links[0])
        if not ok:
            messagebox.showerror("Pi servers", NO_FLASH if not vp.find_flash() else msg, parent=app)
        app.after(1500, refresh)

    prompt = tk.BooleanVar(value=vp.prompt_enabled())

    def toggle():
        vp.set_prompt_enabled(prompt.get())

    bar = ttk.Frame(f)
    bar.pack(fill="x", pady=6, before=out)
    ttk.Button(bar, text="Set up a Pi server", command=start).pack(side="left", padx=(0, 4))
    ttk.Button(bar, text="RustDesk server on a Pi Zero", command=lambda: start(rustdesk_zero=True)).pack(side="left", padx=2)
    ttk.Button(bar, text="Finish a Pi on the USB cable", command=usb).pack(side="left", padx=2)
    ttk.Button(bar, text="Refresh", command=refresh).pack(side="left", padx=2)
    ttk.Checkbutton(f, text="Ask me when I insert an SD card or plug in a Pi by USB (only asks; nothing is erased until you type the card's name)",
                    variable=prompt, command=toggle).pack(anchor="w", before=out)
    refresh()
