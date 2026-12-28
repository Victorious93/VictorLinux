"""Remote storage tab (Tk, Debian edition): optional SMB, NFS, SSHFS, WebDAV and rclone cloud locations for FILES.
Every action is a victor-ctl remote call. Off by default.

Credentials are typed into masked fields, sent to victor-ctl on stdin inside a JSON definition, and the fields are
cleared straight away. They are never shown again and never put on a command line. Remote storage is never used for AI
inference or as a model fallback.
"""
import json
import tkinter as tk
from tkinter import messagebox, ttk

PROTOCOLS = (("smb", "SMB/CIFS share"), ("nfs", "NFS export"), ("sshfs", "SSHFS (SFTP)"), ("webdav", "WebDAV"),
             ("cloud", "Cloud storage (rclone)"))
ROLES = ("documents", "downloads", "outputs", "backups", "models")


def build(app):
    f = ttk.Frame(app.nb, padding=8)
    app.nb.add(f, text="Remote storage")
    ttk.Label(f, wraplength=860, text="Optional: attach SMB, NFS, SSHFS, WebDAV or cloud (rclone) locations as places for your files. "
              "Off by default; nothing is contacted until you turn it on, save a remote and press Connect. Remote storage is for files "
              "only and is never used for AI inference or as a model fallback. Nothing is synced or downloaded automatically, and "
              "credentials stay in a local owner-only file (mode 0600).").pack(anchor="w")
    state = {"remotes": [], "enabled": False}
    status = ttk.Label(f, text="Remote storage: checking...", style="TileSub.TLabel", wraplength=860)
    status.pack(anchor="w", pady=2)
    bar = ttk.Frame(f); bar.pack(fill="x", pady=2)
    box = tk.Listbox(f, height=6, exportselection=False)
    app._themed.append(box)

    def refresh():
        def done(s):
            s = s if isinstance(s, dict) else {}
            state["enabled"] = bool(s.get("enabled"))
            state["remotes"] = s.get("remotes") or []
            missing = [p for p, t in (s.get("tools") or {}).items() if not t.get("available")]
            txt = "Remote storage is ON." if state["enabled"] else "Remote storage is OFF (default). Nothing is contacted while it is off."
            if not s.get("available_state", True):
                txt = s.get("message") or "Choose a VICTORDATA partition or start a temporary session first."
            if missing:
                txt += " Unavailable protocols (tool missing): " + ", ".join(missing) + "."
            status.configure(text=txt)
            box.delete(0, "end")
            for r in state["remotes"]:
                box.insert("end", f"{r['id']}  {r.get('name', '')}  {r.get('protocol', '')}  {r.get('address', '')}  "
                                  f"[{r.get('state', '')}]{'  read-only' if r.get('readonly', True) else ''}"
                                  f"{'  ' + r['mountpoint'] if r.get('mountpoint') else ''}")
        app.bg(lambda: app.ctl("--json", "remote", "status"), done, "checking remote storage...")

    def turn(on):
        app.bg(lambda: app.ctl("--json", "remote", "enable" if on else "disable"),
               lambda r: (app.out(out, "Remote storage turned on." if on else "Remote storage turned off; every remote was disconnected."),
                          refresh()), "updating remote storage...")

    ttk.Button(bar, text="Refresh", command=refresh).pack(side="left", padx=2)
    ttk.Button(bar, text="Turn on", style="Accent.TButton", command=lambda: turn(True)).pack(side="left", padx=2)
    ttk.Button(bar, text="Turn off", style="Danger.TButton", command=lambda: turn(False)).pack(side="left", padx=2)
    box.pack(fill="x", pady=4)

    def selected():
        i = box.curselection()
        if not i:
            messagebox.showwarning("Remote storage", "Select a remote first."); return None
        return state["remotes"][i[0]]

    def connect():
        r = selected()
        if not r:
            return
        if not messagebox.askyesno("Remote storage", f"Connect to {r.get('address', r['id'])}?\n\nOnly connect to locations you trust. "
                                   "Files there are never used for AI inference."):
            return
        app.bg(lambda: app.ctl("--json", "remote", "connect", r["id"], "--confirm", timeout=180),
               lambda x: (app.out(out, f"{x.get('message', 'Connected.')}\nFolder: {x.get('mountpoint', '')}"), refresh()), "connecting...")

    def simple(cmd, msg):
        def go():
            r = selected()
            if not r:
                return
            if cmd == "remove" and not messagebox.askyesno("Remote storage", f"Remove {r.get('name', r['id'])} and delete its saved credentials?"):
                return
            app.bg(lambda: app.ctl("--json", "remote", cmd, r["id"], timeout=120), lambda x: (app.out(out, msg), refresh()), cmd + "...")
        return go

    rb = ttk.Frame(f); rb.pack(fill="x", pady=2)
    ttk.Button(rb, text="Connect...", style="Accent.TButton", command=connect).pack(side="left", padx=2)
    ttk.Button(rb, text="Disconnect", command=simple("disconnect", "Disconnected.")).pack(side="left", padx=2)
    ttk.Button(rb, text="Remove", style="Danger.TButton", command=simple("remove", "Removed; its saved credentials were deleted.")).pack(side="left", padx=2)

    add = ttk.Labelframe(f, text="Add a remote", padding=6); add.pack(fill="x", pady=4)
    proto = tk.StringVar(value="smb")
    fields = {}
    grid = ttk.Frame(add); grid.pack(fill="x")
    ttk.Label(grid, text="Type:").grid(row=0, column=0, sticky="w")
    ttk.Combobox(grid, textvariable=proto, state="readonly", width=24, values=[p for p, _ in PROTOCOLS]).grid(row=0, column=1, sticky="w")
    labels = (("name", "Name:"), ("host", "Host (SMB, NFS, SSHFS):"), ("share", "Share or export (SMB, NFS):"),
              ("path", "Folder on the remote (SSHFS, cloud):"), ("url", "WebDAV URL (https://...):"),
              ("username", "User name:"), ("rclone_type", "Cloud type (rclone, e.g. s3, drive):"))
    for i, (k, lab) in enumerate(labels, start=1):
        ttk.Label(grid, text=lab).grid(row=i, column=0, sticky="w")
        e = ttk.Entry(grid, width=44); e.grid(row=i, column=1, sticky="w", pady=1); fields[k] = e
    ttk.Label(grid, text="Password:").grid(row=len(labels) + 1, column=0, sticky="w")
    pw = ttk.Entry(grid, show="*", width=44); pw.grid(row=len(labels) + 1, column=1, sticky="w", pady=1)
    roles = {r: tk.BooleanVar(value=(r == "documents")) for r in ROLES}
    rr = ttk.Frame(add); rr.pack(fill="x", pady=2)
    ttk.Label(rr, text="Use for:").pack(side="left")
    for r in ROLES:
        ttk.Checkbutton(rr, text=r, variable=roles[r]).pack(side="left", padx=3)
    ro = tk.BooleanVar(value=True)
    save = tk.BooleanVar(value=False)
    ttk.Checkbutton(add, text="Mount read-only (recommended)", variable=ro).pack(anchor="w")
    ttk.Checkbutton(add, text="I agree to save these credentials in a local owner-only file (mode 0600)", variable=save).pack(anchor="w")

    def add_remote():
        d = {"protocol": proto.get(), "readonly": bool(ro.get()), "roles": [r for r in ROLES if roles[r].get()]}
        for k, e in fields.items():
            v = e.get().strip()
            if v:
                d[k] = v
        p = pw.get()
        pw.delete(0, "end")                                   # never kept in the widget
        if p:
            d["password"] = p
            d["confirm_save_credentials"] = bool(save.get())
        payload = json.dumps(d)
        d = None

        def done(s):
            app.out(out, "Remote saved. Select it and press Connect when you want to use it.")
            for e in fields.values():
                e.delete(0, "end")
            save.set(False)
            refresh()
        app.bg(lambda: app.ctl("--json", "remote", "add", "--definition-stdin", stdin=payload), done, "saving remote...")

    ttk.Button(add, text="Save remote", command=add_remote).pack(anchor="w", pady=2)
    out = app.mkout(f)
    app.after(1800, refresh)
