"""Install to disk tab (Tk): Debian spare-disk installer v1.

Dark neon palette (#0B0F1A background, #00E5FF cyan, #FF2BD6 magenta), English only, no white backgrounds.
Dry-run plan preview is the default. No default disk is ever selected. Passphrases are sent on stdin only
and cleared from entry widgets immediately.
"""
import json
import tkinter as tk
from tkinter import messagebox, ttk


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Install to disk")

    ttk.Label(
        f,
        wraplength=860,
        text=(
            "Install VictorLinux Debian to a SPARE / THROWAWAY internal disk (v1). "
            "Live boot stays the default. No dual-boot resizing in v1: the selected target disk "
            "is erased completely (GPT: BIOS boot + EFI FAT32 + Root, GRUB UEFI+BIOS). "
            "Existing VICTORDATA drives are reused in place and never formatted. "
            "Secure Boot is NOT supported in v1 (disable Secure Boot in UEFI firmware)."
        ),
    ).pack(anchor="w")

    warn = ttk.Label(
        f,
        wraplength=860,
        foreground="#FF2BD6",
        text=(
            "BACKUP WARNING: Installing erases the ENTIRE target disk permanently. "
            "Back up important data first (use victor-installed-backup for an existing VictorLinux install)."
        ),
    )
    warn.pack(anchor="w", pady=(4, 4))

    box = tk.Listbox(f, height=6, exportselection=False, bg="#0B0F1A", fg="#E8EEF9", selectbackground="#1D2740", selectforeground="#00E5FF")
    box.pack(fill="x", pady=4)
    app._themed.append(box)

    state = {"disks": [], "last_plan": None}
    encrypt_var = tk.BooleanVar(value=False)

    opt_row = ttk.Frame(f)
    opt_row.pack(fill="x", pady=2)
    ttk.Checkbutton(opt_row, text="Encrypt the disk (LUKS2, argon2id; the startup files in /boot stay unencrypted)", variable=encrypt_var).pack(side="left")

    pw_row = ttk.Frame(f)
    pw_row.pack(fill="x", pady=2)
    ttk.Label(pw_row, text="LUKS2 passphrase (min 8 chars):").pack(side="left")
    pw1 = ttk.Entry(pw_row, show="*", width=22)
    pw1.pack(side="left", padx=4)
    ttk.Label(pw_row, text="Repeat:").pack(side="left")
    pw2 = ttk.Entry(pw_row, show="*", width=22)
    pw2.pack(side="left", padx=4)

    conf_row = ttk.Frame(f)
    conf_row.pack(fill="x", pady=2)
    ttk.Label(conf_row, text="Confirm serial:").pack(side="left")
    serial_ent = ttk.Entry(conf_row, width=18)
    serial_ent.pack(side="left", padx=4)
    ttk.Label(conf_row, text="Erase phrase:").pack(side="left")
    erase_ent = ttk.Entry(conf_row, width=28)
    erase_ent.pack(side="left", padx=4)
    ttk.Label(conf_row, text="Encrypt confirm:").pack(side="left")
    enc_ent = ttk.Entry(conf_row, width=20)
    enc_ent.pack(side="left", padx=4)

    out = app.mkout(f)

    def rescan():
        def done(r):
            state["disks"] = r.get("disks", []) if isinstance(r, dict) else []
            state["last_plan"] = None
            box.delete(0, "end")
            for d in state["disks"]:
                tag = "ELIGIBLE" if d.get("eligible") else "REFUSED"
                gib = int(d.get("size_bytes", 0)) / (1024 ** 3)
                why = "" if d.get("eligible") else "  <- " + "; ".join(d.get("refusal_reasons") or [])
                box.insert("end", f"[{tag}] {d['path']}  {gib:.1f} GiB  {d['model']}  SN:{d['serial'] or 'none'}  ({d['transport'] or '?'}){why}")
            vd = (r.get("victordata_drives") or []) if isinstance(r, dict) else []
            vd_note = f"  Untouched VICTORDATA drives: {len(vd)}." if vd else ""
            app.out(out, f"Found {len(state['disks'])} disk(s). Select a target disk explicitly and click Preview Plan (Dry Run).{vd_note}")
        app.bg(lambda: app.ctl("install", "list"), done, "scanning disks...")

    def selected():
        idx = box.curselection()
        if not idx:
            messagebox.showwarning("Install to disk", "Select a target disk first. No default disk is ever chosen.")
            return None
        return state["disks"][idx[0]]

    def preview_plan():
        d = selected()
        if not d:
            return
        args = ["install", "plan", "--device", d["path"]] + (["--encrypt"] if encrypt_var.get() else [])

        def done(plan):
            state["last_plan"] = plan if isinstance(plan, dict) else None
            app.out(out, json.dumps(plan, indent=2))
        app.bg(lambda: app.ctl(*args), done, "computing dry-run install plan...")

    def run_install():
        d = selected()
        if not d:
            return
        p1, p2 = pw1.get(), pw2.get()
        pw1.delete(0, "end")
        pw2.delete(0, "end")
        enc = encrypt_var.get()
        if enc:
            if len(p1) < 8:
                messagebox.showwarning("Install to disk", "LUKS2 passphrase must be at least 8 characters.")
                return
            if p1 != p2:
                messagebox.showwarning("Install to disk", "LUKS2 passphrases do not match.")
                return
        c_ser = serial_ent.get().strip()
        c_ack = erase_ent.get().strip()
        c_enc = enc_ent.get().strip()
        if not c_ser or not c_ack:
            messagebox.showwarning("Install to disk", "Run Preview Plan first, then enter the disk serial and erase phrase.")
            return
        if not messagebox.askyesno(
            "Confirm Whole-Disk Erase",
            f"ERASE ENTIRE DISK {d['path']} ({d['model']}, SN {d['serial']}) and install VictorLinux Debian?\n\n"
            "This cannot be undone. Existing VICTORDATA drives on other disks are never formatted.",
        ):
            return
        args = [
            "install", "execute",
            "--device", d["path"],
            "--confirm-serial", c_ser,
            "--ack-erase", c_ack,
        ]
        stdin_val = None
        if enc:
            args.extend(["--encrypt", "--confirm-encrypt", c_enc, "--passphrase-stdin"])
            stdin_val = p1 + "\n"

        def done(res):
            app.out(out, json.dumps(res, indent=2))
        app.bg(lambda: app.ctl(*args, stdin=stdin_val, timeout=1800), done, "installing VictorLinux to target disk...")

    btns = ttk.Frame(f)
    btns.pack(fill="x", pady=4)
    ttk.Button(btns, text="Rescan disks", command=rescan).pack(side="left", padx=2)
    ttk.Button(btns, text="Preview Plan (Dry Run)", command=preview_plan).pack(side="left", padx=2)
    ttk.Button(btns, text="Install to Disk (Erases Target)", command=run_install).pack(side="right", padx=2)
    rescan()
