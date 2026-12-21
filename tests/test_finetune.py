"""Small-LLM dataset prep, ROCm presets, TRAINING_RECEIPT dry-run, GGUF export and library registration."""
import json
import os
import stat
import subprocess
import sys

import pytest

import finetune_cli
import finetune_dataset as dataset
import finetune_export as export
import finetune_job as job
import finetune_presets as presets
import modellib
import training_receipt as receipt

ROOT = os.path.join(os.path.dirname(__file__), "..")
ARCH_LIB = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
DEB_LIB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages",
                       "usr", "local", "lib", "victorlinux")
ARCH_CLI = os.path.join(ROOT, "airootfs", "usr", "local", "bin", "victor-finetune")
DEB_CTL = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages",
                       "usr", "local", "bin", "victor-ctl")
RECEIPT_SRC = os.path.join(ROOT, "fleet", "experiments", "training_receipt.py")
VECTORS = os.path.join(ROOT, "fleet", "experiments", "training_receipt_vectors.json")

FACTS = {
    "ram_total": 16 * 2**30,
    "ram_available": 14 * 2**30,
    "vram_total": 16 * 2**30,
    "vram_free": 15 * 2**30,
    "gpu_vendor": "amd",
    "gpu_name": "AMD Radeon RX 6800 XT",
    "gfx": "gfx1030",
    "backend": "rocm",
    "disk_free": 80 * 2**30,
    "hsa_override": "10.3.0",
}
HOST_FLAGS = [
    "--vram-total-mib", "16384", "--vram-free-mib", "15360",
    "--ram-total-mib", "16384", "--ram-available-mib", "14336",
    "--disk-free-mib", "81920", "--backend", "rocm",
]


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    return path


def chat_row(user="Hello", assistant="Hi there"):
    return {"messages": [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]}


def test_shared_modules_match_debian_and_receipt_source():
    for name in ("finetune_dataset.py", "finetune_presets.py", "finetune_job.py",
                 "finetune_export.py", "finetune_cli.py", "training_receipt.py"):
        assert open(os.path.join(ARCH_LIB, name), "rb").read() == open(os.path.join(DEB_LIB, name), "rb").read()
    assert open(RECEIPT_SRC, "rb").read() == open(os.path.join(ARCH_LIB, "training_receipt.py"), "rb").read()


def test_training_receipt_vectors_still_pass():
    cases = json.loads(open(VECTORS, encoding="utf-8").read())
    assert len(cases) >= 18
    for case in cases:
        raw = case["payload"].encode("utf-8")
        if case["expected"] == "invalid":
            with pytest.raises(ValueError):
                receipt.decode(raw)
            continue
        previous = case["previous"]
        prior = receipt.decode(previous.encode("utf-8")) if previous is not None else None
        accepted = receipt.accepts(prior, receipt.decode(raw), case["expected_run_id"])
        assert accepted is (case["expected"] == "accepted"), case["name"]


def test_chat_instruction_and_tool_call_datasets(tmp_path):
    chat = write_jsonl(tmp_path / "chat.jsonl", [chat_row(), chat_row("Q2", "A2 " + ("x" * 40))])
    report = dataset.validate_jsonl(str(chat))
    assert report["ok"] and report["format"] == "chat" and report["records"] == 2
    assert report["chars"]["min"] <= report["chars"]["median"] <= report["chars"]["p95"] <= report["chars"]["max"]
    assert report["tokens_est"]["max"] >= 1

    inst = write_jsonl(tmp_path / "inst.jsonl", [
        {"instruction": "Summarize", "input": "A long note", "output": "Short"},
        {"instruction": "Say hi", "output": "Hello"},
    ])
    prepared = tmp_path / "inst.norm.jsonl"
    report = dataset.validate_jsonl(str(inst), prepare_path=str(prepared))
    assert report["format"] == "instruction" and report["prepared"]
    rows = [json.loads(line) for line in prepared.read_text().splitlines()]
    assert rows[0]["messages"][0]["role"] == "user" and rows[0]["messages"][1]["role"] == "assistant"
    assert oct(prepared.stat().st_mode & 0o777) == "0o600"

    tools = write_jsonl(tmp_path / "tools.jsonl", [{
        "messages": [
            {"role": "user", "content": "Weather?"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function",
                                                                "function": {"name": "lookup", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "sunny"},
            {"role": "assistant", "content": "It is sunny."},
        ],
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
    }])
    report = dataset.validate_jsonl(str(tools))
    assert report["format"] == "tool_call" and report["records"] == 1


def test_malformed_and_secret_lint_fail_closed(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json\n" + json.dumps(chat_row()) + "\n", encoding="utf-8")
    with pytest.raises(dataset.DatasetError, match="malformed"):
        dataset.validate_jsonl(str(bad))

    secret = "ghp_" + ("A" * 24)
    leak = write_jsonl(tmp_path / "leak.jsonl", [chat_row("token " + secret, "ok")])
    with pytest.raises(dataset.DatasetError, match="secrets") as err:
        dataset.validate_jsonl(str(leak))
    assert secret not in str(err.value)
    assert "github_token" in str(err.value)

    pem = write_jsonl(tmp_path / "pem.jsonl", [chat_row("key", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----")])
    with pytest.raises(dataset.DatasetError, match="private_key"):
        dataset.validate_jsonl(str(pem))


def test_presets_and_preflight_all_tiers():
    listed = presets.list_presets()
    assert [p["tier"] for p in listed] == list(presets.TIERS)
    for tier in presets.TIERS:
        cfg = presets.preset_for(tier, dry_run=True)
        assert cfg["env"]["HSA_OVERRIDE_GFX_VERSION"] == "10.3.0"
        assert cfg["gradient_checkpointing"] is True
        report = presets.preflight(tier, facts=FACTS, config=cfg)
        assert report["ok"] and report["host"]["gfx"] == "gfx1030"
    small = presets.preset_for("0.5B-1.5B")
    assert small["method"] == "lora" and small["allow_bf16"] is True
    mid = presets.preset_for("3B-4B")
    assert mid["method"] == "qlora" and mid["quantization"] == "4bit"
    big = presets.preset_for("7B-8B")
    assert big["lora_rank"] == 8 and big["max_seq_len"] == 1024


def test_preflight_blocks_oom_cuda_and_bf16_7b():
    with pytest.raises(presets.PreflightError, match="CUDA"):
        presets.preflight("3B-4B", facts=dict(FACTS, backend="cuda", gpu_vendor="nvidia"))
    with pytest.raises(presets.PreflightError, match="CUDA"):
        presets.preflight("3B-4B", facts=FACTS, extra_flags=["--device", "cuda"])
    tiny = dict(FACTS, vram_total=4 * 2**30, vram_free=3 * 2**30)
    with pytest.raises(presets.PreflightError, match="VRAM"):
        presets.preflight("7B-8B", facts=tiny)
    low_ram = dict(FACTS, ram_total=4 * 2**30, ram_available=3 * 2**30)
    with pytest.raises(presets.PreflightError, match="RAM"):
        presets.preflight("7B-8B", facts=low_ram)
    cfg = presets.preset_for("7B-8B")
    cfg["quantization"] = "bf16"
    cfg["method"] = "lora"
    with pytest.raises(presets.PreflightError, match="16 GB VRAM"):
        presets.preflight("7B-8B", facts=FACTS, config=cfg)
    cfg = presets.preset_for("3B-4B")
    cfg["max_seq_len"] = 8192
    with pytest.raises(presets.PreflightError, match="Sequence length"):
        presets.preflight("3B-4B", facts=FACTS, config=cfg)


def test_dry_run_emits_monotonic_receipt(tmp_path):
    ds = write_jsonl(tmp_path / "train.jsonl", [chat_row(), chat_row("More", "Text")])
    out = tmp_path / "run"
    result = job.run_job(str(ds), "0.5B-1.5B", str(out), dry_run=True, host_facts=FACTS)
    assert result["ok"] and result["promoted"] is False and result["dry_run"] is True
    frames = [receipt.decode(line) for line in (out / "receipt.jsonl").read_bytes().splitlines() if line]
    assert frames[0]["stage"] == "queued" and frames[0]["progress"] is None
    assert frames[-1]["stage"] == "completed"
    assert frames[-1]["progress"]["done"] == frames[-1]["progress"]["total"]
    prev = None
    for frame in frames:
        assert receipt.accepts(prev, frame, result["run_id"])
        prev = frame
        assert frame["synthetic"] is True
        assert set(frame) == {"version", "synthetic", "run_id", "revision", "stage", "progress"}


def test_failed_job_emits_failed_receipt(tmp_path):
    ds = write_jsonl(tmp_path / "train.jsonl", [chat_row()])
    out = tmp_path / "run"
    with pytest.raises((job.JobError, presets.PreflightError), match="CUDA"):
        job.run_job(str(ds), "3B-4B", str(out), dry_run=True, host_facts=dict(FACTS, backend="cuda", gpu_vendor="nvidia"))
    frames = [receipt.decode(line) for line in (out / "receipt.jsonl").read_bytes().splitlines() if line]
    assert frames[-1]["stage"] == "failed"
    prev = None
    for frame in frames:
        assert receipt.accepts(prev, frame, frames[0]["run_id"])
        prev = frame


def test_real_trainer_hook_and_missing_trainer(tmp_path):
    ds = write_jsonl(tmp_path / "train.jsonl", [chat_row()])
    trainer = tmp_path / "trainer"
    trainer.write_text("#!/bin/sh\necho trained\n", encoding="utf-8")
    trainer.chmod(trainer.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "ok"
    result = job.run_job(str(ds), "3B-4B", str(out), dry_run=False, trainer=str(trainer), host_facts=FACTS)
    assert result["ok"] and result["trainer"]["invoked"] is True
    out2 = tmp_path / "missing"
    with pytest.raises(job.JobError, match="trainer"):
        job.run_job(str(ds), "3B-4B", str(out2), dry_run=False, trainer=None, host_facts=FACTS)
    frames = [receipt.decode(line) for line in (out2 / "receipt.jsonl").read_bytes().splitlines() if line]
    assert frames[-1]["stage"] == "failed"


def test_export_quantize_register_no_overwrite_or_promote(tmp_path):
    lib_path = str(tmp_path / "library.json")
    for quant in ("Q4_K_M", "Q5_K_M", "Q8_0"):
        out = tmp_path / f"tiny-{quant}.gguf"
        result = export.export_gguf(str(out), quant=quant, dry_run=True, library_path=lib_path)
        assert result["ok"] and result["registered"] and result["promoted"] is False
        assert result["sha256"] == modellib.sha256_file(str(out))
        lib = modellib.Library(lib_path)
        assert lib.integrity(str(out))["state"] == "ok"
        assert lib.entry(str(out)).get("settings") is None
    with pytest.raises(export.ExportError, match="overwrite"):
        export.export_gguf(str(tmp_path / "tiny-Q4_K_M.gguf"), quant="Q4_K_M", dry_run=True, library_path=lib_path)
    again = tmp_path / "copy-Q4_K_M.gguf"
    export.write_synthetic_gguf(str(again), quant="Q4_K_M")
    # register once, then refuse a second registration of the same path
    export.register_gguf(lib_path, str(again))
    with pytest.raises(export.ExportError, match="overwrite"):
        export.register_gguf(lib_path, str(again))


def test_export_real_hooks(tmp_path):
    quantize = tmp_path / "quantize"
    out = tmp_path / "real-Q8_0.gguf"

    def write_quant():
        quantize.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            f"pathlib.Path({str(out)!r}).write_bytes(b'GGUF' + b'\\0' * 32)\n",
            encoding="utf-8",
        )
        quantize.chmod(0o755)

    merge = tmp_path / "merge"
    convert = tmp_path / "convert"
    for p in (merge, convert):
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    write_quant()
    result = export.export_gguf(
        str(out), quant="Q8_0", dry_run=False,
        merge_cmd=[str(merge)], convert_cmd=[str(convert)], quantize_cmd=[str(quantize)],
        library_path=str(tmp_path / "library.json"),
    )
    assert result["ok"] and result["synthetic"] is False and result["registered"]


def _run(cmd, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
    return r


def test_arch_cli_end_to_end(tmp_path):
    ds = write_jsonl(tmp_path / "chat.jsonl", [chat_row()])
    env = dict(os.environ, VICTOR_DATA=str(tmp_path / "data"))
    os.makedirs(tmp_path / "data" / "config")
    r = _run([sys.executable, ARCH_CLI, "--json", "dataset", "validate", str(ds)], env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["format"] == "chat"
    r = _run([sys.executable, ARCH_CLI, "--json", "preset", "show", "7B-8B"], env)
    assert r.returncode == 0 and json.loads(r.stdout)["method"] == "qlora"
    r = _run([sys.executable, ARCH_CLI, "--json", "preflight", "--tier", "3B-4B", *HOST_FLAGS], env)
    assert r.returncode == 0, r.stderr
    out = tmp_path / "job"
    r = _run([sys.executable, ARCH_CLI, "--json", "train", "--dataset", str(ds), "--tier", "0.5B-1.5B",
              "--output", str(out), "--dry-run", *HOST_FLAGS], env)
    assert r.returncode == 0, r.stderr
    body = json.loads(r.stdout)
    assert body["ok"] and body["promoted"] is False
    gguf = tmp_path / "cli-Q4_K_M.gguf"
    lib = tmp_path / "data" / "config" / "library.json"
    r = _run([sys.executable, ARCH_CLI, "--json", "export", "--out", str(gguf), "--quant", "Q4_K_M",
              "--dry-run", "--library", str(lib)], env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["registered"] is True
    leak = write_jsonl(tmp_path / "leak.jsonl", [chat_row("hf_" + ("b" * 24), "no")])
    r = _run([sys.executable, ARCH_CLI, "dataset", "validate", str(leak)], env)
    assert r.returncode == 2 and "hf_" + ("b" * 24) not in r.stderr


def test_debian_victor_ctl_finetune(tmp_path):
    ds = write_jsonl(tmp_path / "chat.jsonl", [chat_row("Debian", "Ready")])
    data = tmp_path / "data"
    (data / "settings").mkdir(parents=True)
    os.symlink(data, tmp_path / "root")
    env = dict(os.environ, VICTOR_RUN=str(tmp_path), VICTOR_DATA=str(data), PYTHONPATH=DEB_LIB)
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "dataset", "validate", str(ds)], env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["records"] == 1
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "preset", "list"], env)
    assert r.returncode == 0 and len(json.loads(r.stdout)["presets"]) == 3
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "preflight", "--tier", "7B-8B", *HOST_FLAGS], env)
    assert r.returncode == 0, r.stderr
    out = tmp_path / "deb-run"
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "train", "--dataset", str(ds),
              "--tier", "3B-4B", "--output", str(out), "--dry-run", *HOST_FLAGS], env)
    assert r.returncode == 0, r.stderr
    gguf = tmp_path / "deb-Q5_K_M.gguf"
    lib = data / "settings" / "library.json"
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "export", "--out", str(gguf),
              "--quant", "Q5_K_M", "--dry-run", "--library", str(lib)], env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["promoted"] is False
    r = _run([sys.executable, DEB_CTL, "--json", "finetune", "preflight", "--tier", "3B-4B",
              *HOST_FLAGS, "--flag", "--device=cuda"], env)
    assert r.returncode == 2


def test_cli_handle_prepare(tmp_path):
    ds = write_jsonl(tmp_path / "inst.jsonl", [{"instruction": "Hi", "output": "Hello"}])
    out = tmp_path / "norm.jsonl"
    ns = finetune_cli.build_parser("victor-finetune").parse_args(
        ["dataset", "prepare", str(ds), "--out", str(out)]
    )
    report = finetune_cli.handle(ns)
    assert report["ok"] and out.is_file()
