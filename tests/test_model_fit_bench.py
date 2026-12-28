"""Model picker RAM-fit labels, the on-demand local benchmark, and cross-origin refusal."""
import json
import os
import struct

import pytest

import control_center as cc
import modelfit
from cc_ext import model_fit as mf
from test_control_api import request, serving

G = 2 ** 30


def write_gguf(path, arch="llama", layers=32, heads=32, emb=4096, pad=1024):
    """Minimal GGUF v3 header with the metadata the memory estimate reads, plus padding for the file size."""
    def s(x):
        b = x.encode()
        return struct.pack("<Q", len(b)) + b
    kv = [s("general.architecture") + struct.pack("<I", 8) + s(arch)]
    for suffix, val in ((".block_count", layers), (".attention.head_count", heads),
                        (".attention.head_count_kv", heads), (".embedding_length", emb), (".context_length", 4096)):
        kv.append(s(arch + suffix) + struct.pack("<I", 4) + struct.pack("<I", val))
    data = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kv)) + b"".join(kv)
    with open(path, "wb") as f:
        f.write(data + b"\0" * pad)
    return str(path)


# ------------------------------------------------------------ fit estimator --
def test_cpu_thresholds_fits_tight_wont():
    ram = {"available": 8 * G}
    sysdev = {"kind": "system"}
    assert modelfit.classify({"total": 4 * G}, ram, sysdev, "cpu")["label"] == "Fits"
    assert modelfit.classify({"total": 6 * G}, ram, sysdev, "cpu")["label"] == modelfit.FITS      # exactly 75%
    assert modelfit.classify({"total": 7 * G}, ram, sysdev, "cpu")["label"] == "Tight"
    r = modelfit.classify({"total": 9 * G}, ram, sysdev, "cpu")
    assert r["label"] == "Won't fit (would spill to CPU / swap)" and r["warning"]


def test_gpu_backend_is_judged_against_vram_and_reports_spill():
    dev = {"kind": "dedicated", "free": 8 * G}
    big_ram = {"available": 64 * G}
    assert modelfit.classify({"total": 4 * G}, big_ram, dev, "vulkan")["label"] == "Fits"
    assert modelfit.classify({"total": int(7.5 * G)}, big_ram, dev, "cuda")["label"] == "Tight"
    spill = modelfit.classify({"total": 10 * G}, big_ram, dev, "hip")
    assert spill["label"] == modelfit.WONT and spill["spills_to"] == "CPU / system RAM" and spill["gpu"] is True
    swap = modelfit.classify({"total": 10 * G}, {"available": 4 * G}, dev, "vulkan")
    assert swap["label"] == modelfit.WONT and swap["spills_to"] == "swap"
    # CPU backend on the same PC ignores VRAM and uses RAM
    assert modelfit.classify({"total": 10 * G}, big_ram, dev, "cpu")["label"] == "Fits"
    # shared / unknown GPU memory falls back to system RAM
    assert modelfit.classify({"total": 10 * G}, big_ram, {"kind": "shared"}, "vulkan")["memory"] == "available system RAM"


def test_estimate_uses_file_size_kv_cache_and_context(tmp_path):
    p = write_gguf(tmp_path / "m.gguf", pad=4 * 1024 * 1024)
    small = modelfit.model_fit(p, 1024, {"available": 64 * G}, {"kind": "system"}, "cpu")
    large = modelfit.model_fit(p, 32768, {"available": 64 * G}, {"kind": "system"}, "cpu")
    assert small["kv_known"] and large["kv_cache"] > small["kv_cache"]
    assert small["estimated_total"] == small["weights"] + small["kv_cache"] + small["overhead"]
    assert small["weights"] >= 4 * 1024 * 1024
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"not a gguf")
    assert modelfit.model_fit(str(bad), 4096, {"available": G}, {"kind": "system"}, "cpu")["label"] == modelfit.UNKNOWN


# ---------------------------------------------------------------- endpoints --
@pytest.fixture
def control(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp_path / "cache" / "cc.token"))
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    os.makedirs(tmp_path / "data" / "models", exist_ok=True)
    model = write_gguf(tmp_path / "data" / "models" / "tiny.gguf", pad=64 * 1024)
    monkeypatch.setattr(cc, "APP", cc.App(), raising=False)
    cc.cc_ext.load()
    with serving(cc.Handler) as port:
        yield port, {"X-Victor-Token": cc.APP.token}, model, tmp_path


def fake_bench(monkeypatch, calls, pp=321.5, tg=45.25):
    class P:
        pid = os.getpid()
        returncode = 0

        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def poll(self):
            return 0

        def communicate(self, timeout=None):
            return json.dumps([{"n_prompt": 128, "n_gen": 0, "avg_ts": pp},
                               {"n_prompt": 0, "n_gen": 32, "avg_ts": tg}]), ""

        def kill(self):
            pass
    monkeypatch.setattr(mf, "POPEN", P)
    monkeypatch.setattr(mf.os, "access", lambda p, m: True)
    monkeypatch.setattr(cc.App, "plan_llm", lambda self, s: {"backend": "cpu", "binary": "/opt/llama.cpp/cpu/bin/llama-server",
                                                          "ngl": 0, "threads": 2})


def test_fit_list_labels_models_and_never_benchmarks(control, monkeypatch):
    port, h, model, tmp = control
    calls = []
    fake_bench(monkeypatch, calls)
    st, data = request(port, "GET", "/api/model-fit?ctx=4096&backend=cpu", headers=h)
    j = json.loads(data)
    assert st == 200, j
    assert len(j["models"]) == 1 and j["models"][0]["label"] in ("Fits", "Tight", modelfit.WONT, modelfit.UNKNOWN)
    assert "bench" not in j["models"][0]
    assert calls == []                                   # reading the picker never runs a benchmark
    st, _ = request(port, "GET", "/api/model-fit", headers={})
    assert st == 401                                     # session token still required


def test_bench_runs_only_on_demand_saves_result_and_leaves_model_untouched(control, monkeypatch):
    port, h, model, tmp = control
    calls = []
    fake_bench(monkeypatch, calls)
    before = (os.path.getsize(model), os.stat(model).st_mtime_ns, open(model, "rb").read())
    request(port, "GET", "/api/model-fit", headers=h)
    request(port, "GET", "/api/models", headers=h)
    assert calls == []
    st, data = request(port, "POST", "/api/model-bench", {"model": model}, h)
    j = json.loads(data)
    assert st == 200, j
    assert len(calls) == 1 and calls[0][1:3] == ["-m", model] and calls[0][0].endswith("llama-bench")
    r = j["result"]
    assert r["prompt_tokens_per_s"] == 321.5 and r["generation_tokens_per_s"] == 45.25
    assert r["model_file_unchanged"] is True
    assert (os.path.getsize(model), os.stat(model).st_mtime_ns, open(model, "rb").read()) == before
    st, data = request(port, "GET", "/api/model-fit", headers=h)
    saved = json.loads(data)["models"][0]["bench"]
    assert saved["generation_tokens_per_s"] == 45.25 and saved["prompt_tokens_per_s"] == 321.5


def test_bench_refuses_paths_outside_model_dirs_and_running_model(control, monkeypatch):
    port, h, model, tmp = control
    calls = []
    fake_bench(monkeypatch, calls)
    other = write_gguf(tmp / "outside.gguf")
    st, data = request(port, "POST", "/api/model-bench", {"model": other}, h)
    assert st == 400 and "model directory" in json.loads(data)["error"]
    monkeypatch.setattr(cc.APP.llm, "running", lambda: True)
    st, data = request(port, "POST", "/api/model-bench", {"model": model}, h)
    assert st == 400 and "Stop the model" in json.loads(data)["error"]
    assert calls == []


def test_bench_refuses_remote_storage_models(control, monkeypatch):
    port, h, model, tmp = control
    calls = []
    fake_bench(monkeypatch, calls)
    import victorcommon as tc
    monkeypatch.setattr(tc, "inference_refusal", lambda p: "Remote storage is for files only, never inference.", raising=False)
    st, data = request(port, "POST", "/api/model-bench", {"model": model}, h)
    assert st == 400 and "Remote storage" in json.loads(data)["error"]
    assert calls == []


# --------------------------------------------------------- cross-origin --
@pytest.mark.parametrize("extra", [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Origin": "http://localhost:1"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
def test_new_endpoints_refuse_cross_origin_browser_requests(control, monkeypatch, extra):
    port, h, model, tmp = control
    calls = []
    fake_bench(monkeypatch, calls)
    st, _ = request(port, "GET", "/api/model-fit", headers={**h, **extra})
    assert st == 403
    st, _ = request(port, "POST", "/api/model-bench", {"model": model}, {**h, "Content-Type": "application/json", **extra})
    assert st == 403
    assert calls == []


def test_same_origin_control_center_requests_still_work(control):
    port, h, model, tmp = control
    for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        st, data = request(port, "GET", "/api/model-fit", headers={**h, "Origin": origin, "Sec-Fetch-Site": "same-origin"})
        assert st == 200, data
    st, _ = request(port, "GET", "/api/status", headers={**h, "Sec-Fetch-Site": "none"})
    assert st == 200
    st, _ = request(port, "GET", "/api/status", headers=h)          # non-browser local client, no browser headers
    assert st == 200


def test_control_center_listens_on_loopback_only():
    src = open(cc.__file__).read()
    assert 'Server(("127.0.0.1", CC_PORT), Handler)' in src
