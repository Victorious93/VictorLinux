"""Model picker: RAM-fit labels and an on-demand local tokens/sec benchmark for one selected model.

  GET  /api/model-fit?ctx=N&backend=B   fit label for every local model, plus its last saved benchmark (read only)
  POST /api/model-bench {"model": path} run ONE short llama-bench on that local model, only when asked

The benchmark never runs by itself, never downloads anything and never writes to the model file. It refuses models
on remote storage (files only, never inference) when the remote-storage feature is present. Results are saved per
model on the local data partition (or the local cache when no storage is chosen). Nothing leaves the PC.
"""
import json
import os
import subprocess
import threading
import time

import autotune
import hostplan
import modelfit
import victorcommon as tc

BENCH_ARGS = ["-p", "128", "-n", "32", "-r", "1", "-o", "json"]
TIMEOUT_S = 900
LOCK = threading.Lock()
POPEN = subprocess.Popen      # tests replace this


def remote_refusal(path):
    """Refusal text when the model is on remote storage, else None. Uses the shared check when it exists."""
    fn = getattr(tc, "inference_refusal", None)
    if fn is None:
        return None
    try:
        return fn(path)
    except Exception:  # noqa: BLE001 - an optional feature must not break the picker
        return None


def _results_path():
    p = tc.data_path("settings", "model-bench.json")
    if p:
        return p
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(cache, "victorlinux", "model-bench.json")


def _load_results():
    try:
        with open(_results_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_result(key, result):
    d = _load_results()
    d[key] = result
    tc.atomic_write(_results_path(), json.dumps(d, indent=2), 0o600)


def _int(q, name, default):
    v = q.get(name) if isinstance(q, dict) else None
    if isinstance(v, list):
        v = v[0] if v else None
    try:
        return int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _host(app, s, backend_req):
    gl = tc.gpus()
    backend, _reason = tc.choose_backend(backend_req or s.get("backend", "auto"), gl)
    ram = tc.ram_info()
    vk = tc.vulkan_devices() if backend == "vulkan" else None
    return backend, ram, hostplan.select_device(backend, gl, ram, vk)


def fit_list(app, q):
    s = tc.load_settings()
    ctx = max(256, min(_int(q, "ctx", int(s.get("ctx") or 4096)), 1 << 20))
    req = (q.get("backend") or [None])[0] if isinstance(q, dict) else None
    if req not in (None, "", "auto", "vulkan", "hip", "cuda", "cpu"):
        return 400, {"error": "Unknown backend."}
    backend, ram, dev = _host(app, s, None if req in (None, "", "auto") else req)
    saved = _load_results()
    rows = []
    for m in tc.list_models(s["extra_model_dirs"]):
        if "mmproj" in m["name"].lower():
            continue
        row = {"path": m["path"], "name": m["name"], "size": m["size"]}
        row.update(modelfit.model_fit(m["path"], ctx, ram, dev, backend))
        last = saved.get(autotune.model_key(m["path"]))
        if last:
            row["bench"] = last
        rows.append(row)
    return 200, {"models": rows, "ctx": ctx, "backend": backend, "ram": ram,
                 "device": {"kind": dev.get("kind"), "free": dev.get("free"),
                            "name": (dev.get("device") or {}).get("name")},
                 "labels": {"fits": modelfit.FITS, "tight": modelfit.TIGHT, "wont": modelfit.WONT},
                 "note": "Fit is an estimate from the file size, the KV cache for this context and overhead. "
                         "It is a warning, not a block. Nothing is downloaded."}


def _peak_rss(proc):
    """Peak resident memory (bytes) of the benchmark process from /proc/<pid>/status VmHWM."""
    peak = 0
    while proc.poll() is None:
        try:
            with open(f"/proc/{proc.pid}/status") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        peak = max(peak, int(line.split()[1]) * 1024)
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    return peak


def bench(app, b):
    path = b.get("model") if isinstance(b, dict) else None
    if not path or not isinstance(path, str):
        return 400, {"error": "Pick a model first."}
    s = tc.load_settings()
    if path not in [m["path"] for m in tc.list_models(s["extra_model_dirs"])]:
        return 400, {"error": "Model must be inside a configured local model directory."}
    why = remote_refusal(path)
    if why:                                   # remote storage: files only, never inference (a benchmark loads the model)
        return 400, {"error": why}
    if app.llm.running():
        return 400, {"error": "Stop the model first. The benchmark loads a model by itself, and two copies would not fit."}
    if not LOCK.acquire(blocking=False):
        return 400, {"error": "A benchmark is already running."}
    try:
        # Plan backend, GPU layers and threads the same way a model start would. A memory refusal does not stop the
        # benchmark: measuring a model that may not fit is exactly what the owner asked for.
        try:
            plan = app.plan_llm(dict(s, model=path, memory_limit_mb=0))
        except Exception as e:  # noqa: BLE001
            return 400, {"error": f"{type(e).__name__}: {e}"}
        if "error" in plan and not plan.get("binary"):
            if "memory" not in plan["error"].lower():
                return 400, {"error": plan["error"]}
            backend, _ = tc.choose_backend(s.get("backend", "auto"), tc.gpus())
            plan = {"backend": backend, "binary": tc.backends().get(backend) if backend else None, "ngl": 0,
                    "threads": hostplan.default_threads()}
        binary_server = plan.get("binary")
        if not binary_server:
            return 400, {"error": "No llama.cpp runtime is available for this backend."}
        binary = os.path.join(os.path.dirname(binary_server), "llama-bench")
        if not os.access(binary, os.X_OK):
            return 400, {"error": f"llama-bench is not in this image for the {plan.get('backend', 'selected')} backend."}
        ngl = int(plan.get("ngl") or 0)
        threads = int(plan.get("threads") or 0) or hostplan.default_threads()
        cmd = [binary, "-m", path, "-ngl", str(ngl), "-t", str(threads), *BENCH_ARGS]
        before = os.stat(path)
        env = dict(os.environ, LD_LIBRARY_PATH=os.path.dirname(binary))
        t0 = time.time()
        proc = None
        try:
            proc = POPEN(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            peak = _peak_rss(proc)
            out, err = proc.communicate(timeout=TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as e:
            try:
                if proc is not None:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
            return 500, {"error": f"Benchmark failed: {e}"}
        if proc.returncode != 0:
            return 500, {"error": "llama-bench failed: " + (err or out).strip()[-400:]}
        try:
            rows = json.loads(out or "[]")
        except ValueError:
            return 500, {"error": "The benchmark output could not be read."}
        pp = tg = 0.0
        for r in rows:
            if int(r.get("n_gen", 0)) > 0:
                tg = round(float(r.get("avg_ts", 0)), 2)
            elif int(r.get("n_prompt", 0)) > 0:
                pp = round(float(r.get("avg_ts", 0)), 2)
        if tg <= 0:
            return 500, {"error": "The benchmark ran but measured no generation speed."}
        after = os.stat(path)
        result = {"model": os.path.basename(path), "prompt_tokens_per_s": pp, "generation_tokens_per_s": tg,
                  "peak_memory_bytes": peak or None, "backend": plan.get("backend"), "ngl": ngl, "threads": threads,
                  "prompt_tokens": 128, "generation_tokens": 32, "seconds": round(time.time() - t0, 1),
                  "measured_at": tc.now(),
                  "model_file_unchanged": (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)}
        try:
            _save_result(autotune.model_key(path), result)
            result["saved"] = True
        except OSError:
            result["saved"] = False
        return 200, {"ok": True, "result": result}
    finally:
        LOCK.release()


ROUTES = {("GET", "/api/model-fit"): fit_list, ("POST", "/api/model-bench"): bench}
