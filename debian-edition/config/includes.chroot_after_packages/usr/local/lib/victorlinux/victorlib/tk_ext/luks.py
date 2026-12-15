"""Encrypted drives tab (Tk): unlock an existing LUKS1/LUKS2 drive, use it, lock it again. Every action is a victor-ctl call.

The passphrase is typed into a masked field, sent to victor-ctl on stdin, and the field is cleared straight away. Nothing is
formatted or re-keyed, and nothing is saved.
"""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Encrypted drives")
    ttk.Label(f, wraplength=860, text="Open an existing LUKS1 or LUKS2 drive with its passphrase or key file, use it for models and files, "
              "then lock it again. Nothing is formatted or re-keyed, the drive's header is never written and the passphrase is never saved. "
              "Unlocked drives are mounted under /mnt/victor-vol and are locked automatically at shutdown.").pack(anchor="w")
    box = tk.Listbox(f, height=6, exportselection=False)
    box.pack(fill="x", pady=4)
    app._themed.append(box)
    state = {"drives": [], "keyfile": ""}
    ro = tk.BooleanVar(value=False)
    row = ttk.Frame(f); row.pack(fill="x", pady=2)
    ttk.Label(row, text="Passphrase:").pack(side="left")
    pw = ttk.Entry(row, show="*", width=30); pw.pack(side="left", padx=4)
    keyl = ttk.Label(row, text="(no key file)")

    def pick():
        p = filedialog.askopenfilename(title="Choose a key file")
        if p:
            state["keyfile"] = p; keyl.configure(text=p if len(p) < 50 else "..." + p[-47:])

    def nokey():
        state["keyfile"] = ""; keyl.configure(text="(no key file)")

    ttk.Button(row, text="Key file...", command=pick).pack(side="left", padx=2)
    ttk.Button(row, text="Clear key file", command=nokey).pack(side="left", padx=2)
    keyl.pack(side="left", padx=4)
    row2 = ttk.Frame(f); row2.pack(fill="x", pady=2)
    ttk.Checkbutton(row2, text="Read-only (nothing can be written to the drive)", variable=ro).pack(side="left")
    out = app.mkout(f)

    def rescan():
        def done(r):
            state["drives"] = r if isinstance(r, list) else []
            box.delete(0, "end")
            for d in state["drives"]:
                where = f"unlocked: {d['inner']['fstype']} at {', '.join(d['inner']['mountpoints']) or 'not mounted'}" if d["unlocked"] and d["inner"] else "locked"
                box.insert("end", f"{d['path']}  {d['size'] / 2**30:.1f} GiB  {d['model']}  UUID {d['uuid']}  [{where}]")
            app.out(out, f"{len(state['drives'])} encrypted drive(s) found." if state["drives"] else "No LUKS drives found. Plug one in and press Rescan.")
        app.bg(lambda: app.ctl("luks", "list"), done, "looking for encrypted drives...")

    def selected():
        i = box.curselection()
        if not i:
            messagebox.showwarning("Encrypted drives", "Select a drive first."); return None
        return state["drives"][i[0]]

    def unlock():
        d = selected()
        if not d:
            return
        p, kf = pw.get(), state["keyfile"]
        pw.delete(0, "end")                                       # never kept
        if bool(p) == bool(kf):
            messagebox.showwarning("Encrypted drives", "Enter the passphrase OR choose a key file (not both)."); return
        args = ["luks", "unlock", d["uuid"]] + (["--read-only"] if ro.get() else []) + (["--keyfile", kf] if kf else ["--passphrase-stdin"])

        def done(r):
            app.out(out, f"Unlocked (LUKS{r['version']}) and mounted {'read-write' if r['rw'] else 'read-only'} at {r['mountpoint']}\n{r['message']}\n"
                         "Use the Models tab's file chooser to pick models from this folder.")
            rescan()
        app.bg(lambda: app.ctl(*args, stdin=None if kf else p + "\n", timeout=420), done, "unlocking (this can take a while)...")

    def lock():
        d = selected()
        if d:
            app.bg(lambda: app.ctl("luks", "lock", d["uuid"]), lambda r: (app.out(out, "Locked. It is safe to disconnect the drive."), rescan()), "locking...")

    bar = ttk.Frame(f); bar.pack(fill="x", pady=2)
    ttk.Button(bar, text="Rescan", command=rescan).pack(side="left", padx=2)
    ttk.Button(bar, text="Unlock and mount", style="Accent.TButton", command=unlock).pack(side="left", padx=2)
    ttk.Button(bar, text="Lock", command=lock).pack(side="left", padx=2)
    app.after(1500, rescan)
