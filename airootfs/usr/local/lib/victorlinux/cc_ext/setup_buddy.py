"""Setup Buddy tab: toggleable offline step-by-step partner setup guide and troubleshooter.

Runs in the Arch Control Center (127.0.0.1 only, Host-header check, per-session token).
- Default-off and standalone: turning Setup Buddy off hides it and stops all activity.
- No automatic downloads, clones, or installs: every mutating step previews its exact
  command and requires explicit confirmation.
- Offline local brain: queries the local llama.cpp server on 127.0.0.1 only (never
  through a proxy, never any cloud fallback). When no local model is running, falls back
  to deterministic built-in guidance from setup_buddy_steps.json keyed to check results.
"""
import datetime
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

import victorcommon as tc

HERE = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.dirname(HERE)
STEPS_FILE = os.path.join(LIB_DIR, "setup_buddy_steps.json")

OFFLINE_NOTICE = (
    "Local model is not running — showing built-in offline guidance. "
    "Start a local model on the Dashboard (or run llama-server on 127.0.0.1:8080) "
    "for interactive local AI help."
)

BROKER_NOTE = (
    "Uses the local llama.cpp server on 127.0.0.1 only (no cloud fallback, no telemetry). "
    "Task-adapter build and signed model package validation (PR #247) are installed; "
    "a separate multi-adapter broker daemon is not yet built."
)

PUBLIC_REPOS = ("VictorLinux", "VictorBots", "victorsms", "droidcommand-AI", "VictorSuite")


def load_steps_contract():
    with open(STEPS_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def _step_map(contract=None):
    doc = contract or load_steps_contract()
    return {s["id"]: s for s in doc.get("steps", [])}


def _state_path():
    override = os.environ.get("VICTOR_SETUP_BUDDY_STATE")
    if override:
        return override
    dp = tc.data_path("setup_buddy", "state.json")
    if dp:
        return dp
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(xdg, "victorlinux", "setup_buddy.json")


def _default_state():
    return {
        "enabled": False,
        "current_step": "pc_checks",
        "last_checks": None,
        "last_checked_at": None,
    }


def load_state():
    path = _state_path()
    st = _default_state()
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            st["enabled"] = bool(raw.get("enabled", False))
            if isinstance(raw.get("current_step"), str):
                st["current_step"] = raw["current_step"]
            if isinstance(raw.get("last_checks"), dict):
                st["last_checks"] = raw["last_checks"]
            if isinstance(raw.get("last_checked_at"), str):
                st["last_checked_at"] = raw["last_checked_at"]
    except (OSError, ValueError):
        pass
    steps = _step_map()
    if st["current_step"] not in steps and steps:
        st["current_step"] = next(iter(steps))
    return st


def save_state(st):
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tc.atomic_write(path, json.dumps(st, indent=2) + "\n", mode=0o600)
    return st


def classify_checks(raw_checks):
    """Classify raw probe dicts ({id, ok, message}) into PASS / WARNING / FAIL.

    ROCm WARNING rule:
    A failed ROCm/gfx1030 check is reported as WARNING (not FAIL) when both
    the Vulkan check and the local model answer check pass. Otherwise a failed
    ROCm check remains FAIL.
    """
    by_id = {c["id"]: c for c in raw_checks if isinstance(c, dict) and "id" in c}
    vulkan_ok = bool(by_id.get("vulkan", {}).get("ok"))
    model_ok = bool(by_id.get("model-answer", {}).get("ok"))

    results = []
    passed = 0
    warnings = 0
    failed = 0

    for item in raw_checks:
        cid = str(item["id"])
        ok = bool(item.get("ok"))
        msg = str(item.get("message") or "")
        if cid == "rocm":
            if ok:
                status = "PASS"
            elif vulkan_ok and model_ok:
                status = "WARNING"
                if "warning" not in msg.lower():
                    msg = (
                        f"{msg}. Vulkan passed and the model answered, "
                        "so this is a warning, not a failed setup."
                    ).lstrip(". ")
            else:
                status = "FAIL"
        else:
            status = "PASS" if ok else "FAIL"

        if status == "PASS":
            passed += 1
        elif status == "WARNING":
            warnings += 1
        else:
            failed += 1
        results.append({"id": cid, "status": status, "message": msg})

    overall = "PASS" if failed == 0 else "FAIL"
    return {
        "checks": results,
        "summary": {
            "passed": passed,
            "warnings": warnings,
            "failed": failed,
            "overall": overall,
            "rocm_warning_applied": any(
                r["id"] == "rocm" and r["status"] == "WARNING" for r in results
            ),
        },
    }


def step_statuses_from_checks(contract, check_report):
    if not check_report or not isinstance(check_report.get("checks"), list):
        return {s["id"]: "PENDING" for s in contract.get("steps", [])}
    by_id = {c["id"]: c["status"] for c in check_report["checks"]}
    out = {}
    for step in contract.get("steps", []):
        statuses = [by_id[cid] for cid in step.get("check_ids", []) if cid in by_id]
        if not statuses:
            out[step["id"]] = "PENDING"
        elif "FAIL" in statuses:
            out[step["id"]] = "FAIL"
        elif "WARNING" in statuses:
            out[step["id"]] = "WARNING"
        else:
            out[step["id"]] = "PASS"
    return out


def _partner_root():
    return os.environ.get(
        "VICTORIOUS_PARTNER_HOME",
        os.path.join(os.path.expanduser("~"), ".local", "share", "victorious-partner"),
    )


def _run_cmd(args, timeout=5, env=None):
    try:
        p = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except (OSError, subprocess.SubprocessError):
        return 127, "", ""


def _is_loopback_url(url):
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")


def _local_model_endpoint(app):
    """Return (url, headers, mode) for a running loopback llama-server, or (None, None, 'offline')."""
    try:
        if app is not None and getattr(app, "llm", None) is not None and app.llm.running():
            import control_center as cc
            url = f"http://127.0.0.1:{cc.UPSTREAM_PORT}/v1/chat/completions"
            headers = {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + app.ensure_upstream_key(),
            }
            return url, headers, "control_center_llama"
    except Exception:  # noqa: BLE001
        pass

    explicit = os.environ.get("VICTOR_SETUP_BUDDY_MODEL_URL", "").strip()
    if explicit and _is_loopback_url(explicit):
        return explicit, {"Content-Type": "application/json"}, "standalone_llama"

    return None, None, "offline"


def _probe_local_model_answer(app):
    url, headers, _mode = _local_model_endpoint(app)
    if not url:
        return False, "No local model server is running on 127.0.0.1"
    body = {
        "model": "victor-local",
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 16,
        "temperature": 0.0,
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = str(data["choices"][0]["message"]["content"] or "").strip()
        if text:
            return True, "Local model answered a test prompt on 127.0.0.1"
        return False, "Local model replied, but the answer was empty"
    except (OSError, urllib.error.URLError, ValueError, KeyError, IndexError):
        return False, "Local model did not answer on 127.0.0.1"


def probe_system(app):
    """Run read-only local probes matching tools/partner-setup/verify.sh. Never mutates or downloads."""
    raw = []
    root = _partner_root()

    # 1. OS
    os_ok, os_msg = False, "Could not read /etc/os-release"
    try:
        kv = {}
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.strip().split("=", 1)
                    kv[k] = v.strip('"')
        if kv.get("ID") == "ubuntu" and kv.get("VERSION_ID") == "24.04":
            os_ok, os_msg = True, "Ubuntu 24.04"
        else:
            os_msg = f"Expected Ubuntu 24.04, found {kv.get('PRETTY_NAME') or 'unknown'}"
    except OSError:
        pass
    raw.append({"id": "ubuntu", "ok": os_ok, "message": os_msg})

    # 2. GPU
    rc, out, _ = _run_cmd(["lspci", "-nn"])
    gpu_lines = [l for l in out.splitlines() if any(t in l.lower() for t in ("vga", "display", "3d"))]
    gpu_text = " ".join(gpu_lines).lower()
    if rc == 0 and ("6800 xt" in gpu_text or "73bf" in gpu_text):
        raw.append({"id": "gpu", "ok": True, "message": "Radeon RX 6800 XT detected"})
    else:
        raw.append({"id": "gpu", "ok": False, "message": "RX 6800 XT not detected"})

    # 3. amdgpu driver
    amd_ok = os.path.isdir("/sys/module/amdgpu")
    if not amd_ok:
        rc, out, _ = _run_cmd(["lsmod"])
        amd_ok = rc == 0 and any(line.split()[:1] == ["amdgpu"] for line in out.splitlines())
    raw.append({
        "id": "amdgpu",
        "ok": amd_ok,
        "message": "AMD graphics driver is loaded" if amd_ok else "AMD graphics driver is not loaded",
    })

    # 4. Vulkan (primary path)
    if shutil.which("vulkaninfo"):
        rc, out, _ = _run_cmd(["vulkaninfo", "--summary"])
        vk_ok = rc == 0 and any(tok in out.upper() for tok in ("6800", "AMD", "RADV"))
        raw.append({
            "id": "vulkan",
            "ok": vk_ok,
            "message": "Vulkan sees an AMD graphics device" if vk_ok else "Vulkan did not report an AMD graphics device",
        })
    else:
        raw.append({"id": "vulkan", "ok": False, "message": "vulkaninfo is not installed"})

    # 5. ROCm (experimental; classified after vulkan + model-answer)
    rocminfo = shutil.which("rocminfo") or ("/opt/rocm/bin/rocminfo" if os.access("/opt/rocm/bin/rocminfo", os.X_OK) else None)
    if not rocminfo:
        raw.append({"id": "rocm", "ok": False, "message": "rocminfo is not installed"})
    else:
        env = dict(os.environ)
        env["HSA_OVERRIDE_GFX_VERSION"] = "10.3.0"
        rc, out, _ = _run_cmd([rocminfo], env=env)
        if rc == 0 and "gfx1030" in out.lower():
            raw.append({"id": "rocm", "ok": True, "message": "ROCm sees gfx1030"})
        else:
            raw.append({"id": "rocm", "ok": False, "message": "ROCm did not report gfx1030"})

    # 6. Python
    venv_py = os.path.join(root, "venv", "bin", "python")
    if os.access(venv_py, os.X_OK):
        raw.append({"id": "python", "ok": True, "message": "Partner Python environment works"})
    elif shutil.which("python3"):
        raw.append({"id": "python", "ok": True, "message": "System python3 is available (partner venv not created yet)"})
    else:
        raw.append({"id": "python", "ok": False, "message": "Python environment is missing"})

    # 7. llama.cpp runtime
    llama_bin = os.path.join(root, "bin", "llama-server")
    llama_ok = os.access(llama_bin, os.X_OK) or bool(shutil.which("llama-server"))
    raw.append({
        "id": "llama",
        "ok": llama_ok,
        "message": "Model runtime llama-server is present" if llama_ok else "Model runtime llama-server is missing",
    })

    # 8. Public repos
    for name in PUBLIC_REPOS:
        present = os.path.isdir(os.path.join(root, "repos", name, ".git"))
        raw.append({
            "id": f"repo-{name}",
            "ok": present,
            "message": f"{name} is downloaded" if present else f"{name} is not downloaded",
        })

    # 9. Model file
    model_dir = os.path.join(root, "models")
    ggufs = []
    if os.path.isdir(model_dir):
        ggufs = [f for f in os.listdir(model_dir) if f.endswith(".gguf")]
    if not ggufs:
        try:
            ggufs = [m.get("name") for m in tc.list_models() if m.get("name")]
        except Exception:  # noqa: BLE001
            ggufs = []
    raw.append({
        "id": "model-file",
        "ok": bool(ggufs),
        "message": f"Local GGUF model found ({ggufs[0]})" if ggufs else "No local GGUF model file found",
    })

    # 10. Model answer + local reachability
    ans_ok, ans_msg = _probe_local_model_answer(app)
    raw.append({"id": "model-answer", "ok": ans_ok, "message": ans_msg})

    # 11. Phone USB debugging (never includes serial numbers)
    if not shutil.which("adb"):
        raw.append({"id": "phone", "ok": False, "message": "adb is not installed"})
    else:
        rc, out, _ = _run_cmd(["adb", "devices"])
        lines = [l.strip().split() for l in out.splitlines()[1:] if l.strip()]
        has_dev = any(len(p) >= 2 and p[1] == "device" for p in lines)
        has_unauth = any(len(p) >= 2 and p[1] == "unauthorized" for p in lines)
        if has_dev:
            raw.append({"id": "phone", "ok": True, "message": "Phone is connected over USB and allowed"})
        elif has_unauth:
            raw.append({"id": "phone", "ok": False, "message": "Phone is plugged in but has not tapped Allow"})
        else:
            raw.append({"id": "phone", "ok": False, "message": "No phone is connected over USB"})

    # 12. Local model service reachable
    raw.append({
        "id": "model-link-local",
        "ok": ans_ok,
        "message": (
            "Local model service is reachable on 127.0.0.1 only (not phone Model Link pairing)"
            if ans_ok
            else "Local model service is not reachable on 127.0.0.1"
        ),
    })
    return raw


def read_verify_tsv(path=None):
    tsv_path = path or os.path.join(_partner_root(), "state", "last-verify.tsv")
    raw = []
    with open(tsv_path, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) == 3:
                status, cid, msg = parts
                raw.append({"id": cid, "ok": status == "PASS", "message": msg})
    return raw


def brain_status(app):
    url, _headers, mode = _local_model_endpoint(app)
    adapter_available = False
    package_available = False
    base_candidates = []
    try:
        import task_adapter
        adapter_available = True
        base_candidates = sorted(getattr(task_adapter, "BASE_CANDIDATES", {}).keys())
    except Exception:  # noqa: BLE001
        pass
    try:
        import model_package  # noqa: F401
        package_available = True
    except Exception:  # noqa: BLE001
        pass
    return {
        "model_running": url is not None,
        "mode": mode,
        "loopback_only": True,
        "cloud_fallback": False,
        "telemetry": False,
        "task_adapter_installed": adapter_available,
        "model_package_installed": package_available,
        "base_candidates": base_candidates,
        "broker_note": BROKER_NOTE,
        "offline_notice": OFFLINE_NOTICE if url is None else "",
    }


def deterministic_guidance(contract, step_id, check_report, question=""):
    """Deterministic built-in guidance when no local model is running."""
    steps = _step_map(contract)
    step = steps.get(step_id) or next(iter(steps.values()))
    lines = [
        f"Step {step['order']}: {step['title']}",
        step["plain_english"],
        f"What you should see: {step['what_you_should_see']}",
    ]

    checks = (check_report or {}).get("checks") or []
    by_id = {c["id"]: c for c in checks}
    step_checks = [by_id[cid] for cid in step.get("check_ids", []) if cid in by_id]
    failing = [c for c in checks if c["status"] == "FAIL"]
    warnings = [c for c in checks if c["status"] == "WARNING"]

    if step_checks:
        lines.append("Latest checks for this step:")
        for c in step_checks:
            lines.append(f"- {c['status']}: {c['id']} — {c['message']}")

    trouble = step.get("troubleshooting") or {}
    fixes = []
    for c in step_checks:
        if c["status"] in ("FAIL", "WARNING"):
            hint = trouble.get(c["id"]) or (trouble.get("repos") if c["id"].startswith("repo-") else None)
            if hint:
                fixes.append(f"- Fix ({c['id']}): {hint}")

    if not fixes and failing:
        lines.append("Other failing checks found:")
        for c in failing[:5]:
            lines.append(f"- FAIL: {c['id']} — {c['message']}")
    if fixes:
        lines.append("Suggested next fixes:")
        lines.extend(fixes)
    elif warnings:
        for c in warnings:
            if c["id"] == "rocm":
                lines.append(
                    "Note on ROCm WARNING: Vulkan passed and the local model answered, "
                    "so a ROCm/gfx1030 warning does not fail your setup."
                )

    q_low = (question or "").lower()
    if "rocm" in q_low or "gfx1030" in q_low:
        lines.append(
            "ROCm rule: Vulkan is the primary GPU path on RX 6800 XT. "
            "ROCm is experimental and counts as WARNING (not FAIL) when Vulkan and model-answer both pass."
        )
    elif "phone" in q_low or "adb" in q_low or "usb" in q_low:
        lines.append(
            "Phone tip: Enable USB debugging under Developer options, unlock the phone, "
            "plug in a data USB cable, and tap Allow on 'Allow USB debugging?'."
        )
    elif "download" in q_low or "model" in q_low:
        lines.append(
            "Download rule: VictorLinux never downloads models automatically. "
            "Review the command preview and tick confirmation before running any download."
        )

    return "\n".join(lines)


def _ask_local_model(url, headers, system_prompt, user_prompt):
    if not _is_loopback_url(url):
        raise ValueError("Refused non-loopback model URL")
    body = {
        "model": "victor-local",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 384,
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"] or "").strip()


# ----------------------------------------------------------------- routes --


def get_state(app, q):
    contract = load_steps_contract()
    st = load_state()
    checks = st.get("last_checks")
    return 200, {
        "enabled": st["enabled"],
        "current_step": st["current_step"],
        "schema_version": contract["schema_version"],
        "target_hardware": contract["target_hardware"],
        "rules": contract["rules"],
        "steps": contract["steps"],
        "step_statuses": step_statuses_from_checks(contract, checks),
        "checks": checks,
        "last_checked_at": st.get("last_checked_at"),
        "brain": brain_status(app),
    }


def get_steps(app, q):
    return 200, load_steps_contract()


def toggle(app, b):
    if not isinstance(b, dict) or not isinstance(b.get("enabled"), bool):
        return 400, {"error": "enabled must be true or false."}
    st = load_state()
    st["enabled"] = b["enabled"]
    save_state(st)
    return 200, {
        "ok": True,
        "enabled": st["enabled"],
        "message": "Setup Buddy turned on." if st["enabled"] else "Setup Buddy turned off.",
    }


def select_step(app, b):
    step_id = str((b or {}).get("step_id") or "").strip()
    steps = _step_map()
    if step_id not in steps:
        return 400, {"error": "Unknown setup step."}
    st = load_state()
    st["current_step"] = step_id
    save_state(st)
    return 200, {"ok": True, "current_step": step_id, "step": steps[step_id]}


def run_check(app, b):
    st = load_state()
    if not st["enabled"]:
        return 400, {"error": "Setup Buddy is off. Turn it on before running checks."}
    b = b or {}
    if b.get("use_tsv"):
        try:
            raw = read_verify_tsv()
        except OSError:
            return 404, {"error": "No partner-setup verify report (last-verify.tsv) found yet."}
    else:
        raw = probe_system(app)
    report = classify_checks(raw)
    checked_at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    st["last_checks"] = report
    st["last_checked_at"] = checked_at
    save_state(st)
    contract = load_steps_contract()
    return 200, {
        "ok": True,
        "checks": report,
        "last_checked_at": checked_at,
        "step_statuses": step_statuses_from_checks(contract, report),
    }


def run_action(app, b):
    st = load_state()
    if not st["enabled"]:
        return 400, {"error": "Setup Buddy is off. Turn it on first."}
    b = b or {}
    step_id = str(b.get("step_id") or st["current_step"]).strip()
    steps = _step_map()
    step = steps.get(step_id)
    if not step:
        return 400, {"error": "Unknown setup step."}

    if step.get("requires_confirmation") and b.get("confirm") is not True:
        return 400, {
            "error": (
                "Explicit confirmation is required before running this command. "
                "Review the command preview and tick the confirmation box first."
            ),
            "requires_confirmation": True,
            "step_id": step_id,
            "command_preview": step["command_preview"],
        }

    if not step.get("mutates_or_downloads"):
        return run_check(app, {"step_id": step_id})

    return 200, {
        "ok": True,
        "confirmed": True,
        "step_id": step_id,
        "command_preview": step["command_preview"],
        "message": (
            "Confirmation recorded. Run the exact command shown above in Terminal "
            "when ready — VictorLinux never starts background downloads or installs."
        ),
    }


def ask(app, b):
    st = load_state()
    if not st["enabled"]:
        return 400, {"error": "Setup Buddy is off. Turn it on to ask for help."}
    b = b or {}
    question = str(b.get("question") or "").strip()
    if not question:
        return 400, {"error": "Type a question first."}
    if len(question) > 1000:
        return 400, {"error": "Question is too long (1000 characters max)."}

    contract = load_steps_contract()
    steps = _step_map(contract)
    step_id = str(b.get("step_id") or st["current_step"]).strip()
    if step_id not in steps:
        step_id = st["current_step"]
    step = steps[step_id]
    checks = st.get("last_checks")

    url, headers, mode = _local_model_endpoint(app)
    if url is not None:
        sys_prompt = (
            "You are VictorLinux Setup Buddy, an offline setup assistant for a non-technical user. "
            "Use plain English, one step at a time. Never suggest formatting disks, flashing phones, "
            "unlocking bootloaders, or entering secrets. Remember: Vulkan is primary on RX 6800 XT; "
            "a failed ROCm/gfx1030 check is a WARNING when Vulkan and model-answer both pass."
        )
        check_lines = []
        if checks and isinstance(checks.get("checks"), list):
            for c in checks["checks"]:
                check_lines.append(f"{c['status']}: {c['id']} — {c['message']}")
        user_prompt = (
            f"Current step ({step['order']}/8): {step['title']}\n"
            f"Step summary: {step['plain_english']}\n"
            f"Latest checks:\n" + ("\n".join(check_lines) if check_lines else "Not run yet.") + "\n\n"
            f"User question: {question}"
        )
        try:
            answer = _ask_local_model(url, headers, sys_prompt, user_prompt)
            if answer:
                return 200, {
                    "ok": True,
                    "source": mode,
                    "model_running": True,
                    "notice": "",
                    "step_id": step_id,
                    "answer": answer,
                }
        except (OSError, urllib.error.URLError, ValueError, KeyError, IndexError):
            pass

    return 200, {
        "ok": True,
        "source": "offline_fallback",
        "model_running": False,
        "notice": OFFLINE_NOTICE,
        "step_id": step_id,
        "answer": deterministic_guidance(contract, step_id, checks, question),
    }


ROUTES = {
    ("GET", "/api/setup-buddy/state"): get_state,
    ("GET", "/api/setup-buddy/steps"): get_steps,
    ("POST", "/api/setup-buddy/toggle"): toggle,
    ("POST", "/api/setup-buddy/step"): select_step,
    ("POST", "/api/setup-buddy/check"): run_check,
    ("POST", "/api/setup-buddy/action"): run_action,
    ("POST", "/api/setup-buddy/ask"): ask,
}
