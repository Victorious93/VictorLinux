"""Linked devices tab (Tk): Model Link named keys through `victor-ctl link ...`.

Pure helpers in this module do not import Tk, so unit tests run without a display.
The Control Center stays local. A newly minted key is shown once in a copyable
dialog and is never written to the key store or to disk.
"""
from .. import linkkeys, modellink

TAB_TITLE = "Linked devices"
SECRET_FIELDS = ("api_key", "key", "token", "hash", "pairing_secret")
BG = "#0b0f1a"
ACCENT = "#00e5ff"
ACCENT2 = "#ff2bd6"
PANEL = "#161e31"
FG = "#e8eef9"
ON_ACCENT = "#05121a"


def parse_name(raw):
    name = (raw or "").strip()
    if not name:
        raise ValueError("Enter a device name.")
    if not linkkeys.NAME_RE.match(name):
        raise ValueError("Key name: up to 48 letters, digits, spaces and . : @ ( ) - _")
    return name


def parse_models(raw):
    text = (raw or "").strip()
    if text == "*":
        return "*"
    if not text:
        raise ValueError("Models must be '*' or a comma-separated list of .gguf file names.")
    names = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if item == "*":
            raise ValueError("Use '*' alone, or a comma-separated list of .gguf file names.")
        if not modellink.MODEL_NAME_RE.match(item) or "/" in item:
            raise ValueError("Model names are .gguf file names without folders.")
        if item not in names:
            names.append(item)
    if not names:
        raise ValueError("Models must be '*' or a comma-separated list of .gguf file names.")
    if len(names) > modellink.MAX_MODELS:
        raise ValueError("Models must be '*' or a list of up to %d model file names." % modellink.MAX_MODELS)
    return names


def parse_scope(raw):
    scope = (raw or "").strip().lower()
    if scope not in modellink.SCOPES:
        raise ValueError("Scope must be 'private' or 'mesh'.")
    return scope


def parse_rpm(raw):
    text = str(raw if raw is not None else "").strip()
    if not text or not (text.isdigit() or (text.startswith("-") and text[1:].isdigit())):
        raise ValueError("The limit must be a whole number.")
    rpm = int(text)
    if not 0 <= rpm <= 100000:
        raise ValueError("The limit must be 0-100000 requests per minute (0 = none).")
    return rpm


def format_models(models):
    if models == "*":
        return "*"
    if isinstance(models, list):
        return ", ".join(models) if models else "(none)"
    return str(models or "")


def format_device_line(device):
    models = format_models(device.get("models"))
    scope = device.get("scope") or "private"
    rpm = device.get("rpm") or 0
    status = device.get("status") or ("paused" if device.get("paused") else "active")
    name = device.get("name") or "Unnamed key"
    kid = device.get("id") or "?"
    limit = "no rpm limit" if not rpm else ("%s/min" % rpm)
    return "%s  [%s]  id %s  models %s  scope %s  %s" % (name, status, kid, models, scope, limit)


def devices_from_list(payload):
    if not isinstance(payload, dict):
        return []
    rows = payload.get("devices")
    if not isinstance(rows, list):
        rows = [k for k in (payload.get("keys") or []) if isinstance(k, dict) and k.get("linked")]
    out = []
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            out.append(strip_secrets(row))
    return out


def strip_secrets(value):
    if isinstance(value, dict):
        return {k: strip_secrets(v) for k, v in value.items() if k not in SECRET_FIELDS}
    if isinstance(value, list):
        return [strip_secrets(v) for v in value]
    return value


def minted_key_from_create(payload):
    if not isinstance(payload, dict):
        raise ValueError("The gateway did not return a new key.")
    key = payload.get("api_key")
    if not isinstance(key, str) or not key.startswith("victor-") or len(key) < 12:
        raise ValueError("The gateway did not return a new key.")
    return key


def create_args(name, models, scope, rpm):
    name = parse_name(name)
    models = parse_models(models if isinstance(models, str) else format_models(models))
    scope = parse_scope(scope)
    rpm = parse_rpm(rpm)
    models_arg = "*" if models == "*" else ",".join(models)
    return ["link", "create", name, "--models", models_arg, "--scope", scope, "--rpm", str(rpm)]


def set_args(kid, models, scope, rpm):
    if not kid:
        raise ValueError("Select a linked device first.")
    models = parse_models(models if isinstance(models, str) else format_models(models))
    scope = parse_scope(scope)
    rpm = parse_rpm(rpm)
    models_arg = "*" if models == "*" else ",".join(models)
    return ["link", "set", kid, "--models", models_arg, "--scope", scope, "--rpm", str(rpm)]


def revoke_confirm_text(device):
    name = (device or {}).get("name") or "this device"
    kid = (device or {}).get("id") or ""
    extra = (" (%s)" % kid) if kid else ""
    return "Revoke %s%s? Its key stops working immediately." % (name, extra)


def summary_text(devices):
    if not devices:
        return "No linked devices yet. Add a device key here, or pair a phone while a pairing window is open."
    lines = ["%d linked device(s). Keys are stored as hashes only." % len(devices)]
    lines.extend(format_device_line(d) for d in devices)
    return "\n".join(lines)


def build(app):
    import tkinter as tk
    from tkinter import messagebox, ttk

    frame = ttk.Frame(app.nb, padding=8)
    app.nb.add(frame, text=TAB_TITLE)
    ttk.Label(frame, text="MODEL LINK", style="Eyebrow.TLabel").pack(anchor="w")
    ttk.Label(frame, wraplength=860, text="Named keys for phones and other clients that use this PC's models. "
              "Each device gets a model allowlist, a private or mesh scope, and a requests-per-minute limit. "
              "Pause stops the device until you resume it. Revoke deletes its key at once. "
              "This tab stays on this PC. A new key is shown once so you can copy it; only its hash is stored.").pack(anchor="w")

    state = {"devices": []}
    box = tk.Listbox(frame, height=7, exportselection=False)
    box.pack(fill="x", pady=4)
    app._themed.append(box)

    form = ttk.LabelFrame(frame, text="Device policy", padding=6)
    form.pack(fill="x", pady=4)
    name_var, models_var = tk.StringVar(), tk.StringVar(value="*")
    scope_var, rpm_var = tk.StringVar(value="private"), tk.StringVar(value=str(modellink.DEFAULT_RPM))
    ttk.Label(form, text="Name").grid(row=0, column=0, sticky="w")
    ttk.Entry(form, textvariable=name_var).grid(row=0, column=1, sticky="ew", padx=4, pady=2)
    ttk.Label(form, text="Models (* or comma-separated .gguf names)").grid(row=1, column=0, sticky="w")
    ttk.Entry(form, textvariable=models_var).grid(row=1, column=1, sticky="ew", padx=4, pady=2)
    ttk.Label(form, text="Scope").grid(row=2, column=0, sticky="w")
    scope_box = ttk.Combobox(form, textvariable=scope_var, values=list(modellink.SCOPES), state="readonly", width=12)
    scope_box.grid(row=2, column=1, sticky="w", padx=4, pady=2)
    app._themed.append(scope_box)
    ttk.Label(form, text="Requests per minute (0 = no limit)").grid(row=3, column=0, sticky="w")
    ttk.Entry(form, textvariable=rpm_var, width=12).grid(row=3, column=1, sticky="w", padx=4, pady=2)
    form.columnconfigure(1, weight=1)

    detail = ttk.Label(frame, wraplength=860, justify="left",
                       text="Select a linked device to edit, pause, resume, or revoke it.")
    detail.pack(anchor="w", pady=(2, 4))
    out = app.mkout(frame)

    def selected():
        index = box.curselection()
        if not index:
            messagebox.showinfo(TAB_TITLE, "Select a linked device first.")
            return None
        return state["devices"][index[0]]

    def fill_form(device):
        if not device:
            return
        name_var.set(device.get("name") or "")
        models_var.set(format_models(device.get("models") or "*"))
        scope_var.set(device.get("scope") or "private")
        rpm_var.set(str(device.get("rpm") if device.get("rpm") is not None else modellink.DEFAULT_RPM))
        detail.configure(text=format_device_line(device))

    def show_list(payload):
        devices = devices_from_list(payload)
        state["devices"] = devices
        box.delete(0, "end")
        for device in devices:
            box.insert("end", format_device_line(device))
        app.out(out, summary_text(devices))
        if devices:
            box.selection_set(0)
            fill_form(devices[0])
        else:
            detail.configure(text="No linked devices yet.")

    def refresh():
        app.bg(lambda: app.ctl("link", "list"), show_list, "reading linked devices...")

    def show_minted_key(key, name):
        win = tk.Toplevel(app)
        win.title("Copy this key now")
        win.configure(bg=BG)
        win.transient(app)
        tk.Label(win, text="New key for %s" % name, bg=BG, fg=ACCENT2, font=("Sans", 10, "bold")).pack(anchor="w", padx=12, pady=(12, 4))
        tk.Label(win, wraplength=520, justify="left", bg=BG, fg=FG,
                 text="Copy this key now. It is not shown again and is not written to the key store.").pack(anchor="w", padx=12)
        field = tk.Entry(win, width=64, bg=PANEL, fg=FG, insertbackground=ACCENT,
                         highlightthickness=1, highlightbackground=ACCENT, highlightcolor=ACCENT, relief="flat")
        field.pack(fill="x", padx=12, pady=8)
        field.insert(0, key)
        field.configure(state="readonly")
        app._themed.append(field)

        def copy_key():
            app.clipboard_clear()
            app.clipboard_append(key)
            app.status_var.set("copied the new linked-device key (shown once)")

        def close():
            field.configure(state="normal")
            field.delete(0, "end")
            field.configure(state="readonly")
            win.destroy()

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=12, pady=(0, 12))
        tk.Button(bar, text="Copy key", command=copy_key, bg=ACCENT, fg=ON_ACCENT,
                  activebackground="#5cf0ff", activeforeground=ON_ACCENT, relief="flat", padx=12, pady=6).pack(side="left")
        tk.Button(bar, text="I have copied the key", command=close, bg=PANEL, fg=FG,
                  activebackground="#1d2740", activeforeground=FG, relief="flat", padx=12, pady=6).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", close)
        field.focus_set()
        field.selection_range(0, "end")

    def add_device():
        try:
            args = create_args(name_var.get(), models_var.get(), scope_var.get(), rpm_var.get())
        except ValueError as exc:
            messagebox.showerror(TAB_TITLE, str(exc))
            return
        name = args[2]

        def done(result):
            try:
                key = minted_key_from_create(result)
            except ValueError as exc:
                messagebox.showerror(TAB_TITLE, str(exc))
                return
            show_minted_key(key, name)
            name_var.set("")
            refresh()

        app.bg(lambda: app.ctl(*args), done, "creating linked-device key...")

    def save_policy():
        device = selected()
        if not device:
            return
        try:
            args = set_args(device["id"], models_var.get(), scope_var.get(), rpm_var.get())
        except ValueError as exc:
            messagebox.showerror(TAB_TITLE, str(exc))
            return
        app.bg(lambda: app.ctl(*args), lambda _r: refresh(), "saving device policy...")

    def pause_or_resume(action):
        device = selected()
        if not device:
            return
        app.bg(lambda: app.ctl("link", action, device["id"]), lambda _r: refresh(),
               "pausing device..." if action == "pause" else "resuming device...")

    def revoke_device():
        device = selected()
        if not device:
            return
        if messagebox.askyesno("Revoke linked device", revoke_confirm_text(device)):
            app.bg(lambda: app.ctl("link", "revoke", device["id"]), lambda _r: refresh(), "revoking device...")

    def on_select(_event=None):
        index = box.curselection()
        if index:
            fill_form(state["devices"][index[0]])

    box.bind("<<ListboxSelect>>", on_select)
    bar = ttk.Frame(frame)
    bar.pack(fill="x", pady=4, before=out)
    ttk.Button(bar, text="Refresh", command=refresh).pack(side="left", padx=2)
    ttk.Button(bar, text="Add linked device", style="Accent.TButton", command=add_device).pack(side="left", padx=2)
    ttk.Button(bar, text="Save policy", command=save_policy).pack(side="left", padx=2)
    ttk.Button(bar, text="Pause", command=lambda: pause_or_resume("pause")).pack(side="left", padx=2)
    ttk.Button(bar, text="Resume", command=lambda: pause_or_resume("resume")).pack(side="left", padx=2)
    ttk.Button(bar, text="Revoke", style="Danger.TButton", command=revoke_device).pack(side="left", padx=2)
    app.after(1000, refresh)
