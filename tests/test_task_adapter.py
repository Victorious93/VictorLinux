"""Host tests for the task-adapter pipeline and signed model package format.

No GPU, no trainer, no downloads. Signing keys are generated in a temp dir with openssl.
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
ARCH_LIB = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
DEB_LIB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages",
                       "usr", "local", "lib", "victorlinux")
ARCH_CLI = os.path.join(ROOT, "airootfs", "usr", "local", "bin", "victor-finetune")
sys.path.insert(0, ARCH_LIB)

import model_package as pkg  # noqa: E402
import task_adapter as adapter  # noqa: E402

HOST = [
    "--vram-total-mib", "16384", "--vram-free-mib", "15360",
    "--ram-total-mib", "16384", "--ram-available-mib", "14336",
    "--disk-free-mib", "81920", "--backend", "rocm",
]
FACTS = {
    "ram_total": 16 * 2**30, "ram_available": 14 * 2**30,
    "vram_total": 16 * 2**30, "vram_free": 15 * 2**30,
    "gpu_vendor": "amd", "gpu_name": "AMD Radeon RX 6800 XT", "gfx": "gfx1030",
    "backend": "rocm", "disk_free": 80 * 2**30, "hsa_override": "10.3.0",
}

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl needed for Ed25519")


def write_dataset(path):
    rows = [
        {"messages": [{"role": "user", "content": "Running late"},
                      {"role": "assistant", "content": "No problem, see you soon."}]},
        {"messages": [{"role": "user", "content": "On my way"},
                      {"role": "assistant", "content": "Great, thanks!"}]},
    ]
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    return path


def gen_key(path):
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(path)], check=True)
    return str(path)


def build(tmp_path, task="sms-reply", name="run", **kw):
    ds = write_dataset(tmp_path / "sms.jsonl")
    kw.setdefault("host_facts", FACTS)
    return adapter.build_task_adapter(task, ds, str(tmp_path / name), dry_run=True, **kw)


def manifest(package_dir):
    with open(os.path.join(package_dir, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def save_manifest(package_dir, m):
    with open(os.path.join(package_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(m, f)


def test_dry_run_builds_signed_package_for_each_task(tmp_path):
    key = gen_key(tmp_path / "sign.pem")
    for task in ("sms-reply", "urgency", "file-category"):
        res = build(tmp_path, task=task, name=task, base_model_id="qwen3-0.6b", sign_key=key)
        assert res["ok"] and res["dry_run"] and res["signed"]
        assert res["downloaded"] is False and res["gpu_used"] is False and res["promoted"] is False
        m = manifest(res["package"])
        assert m["task"] == task
        assert m["base_model"]["id"] == "qwen3-0.6b"
        assert m["license"] == "Apache-2.0"
        assert m["min_ram_mb"] == 1200
        assert m["synthetic"] is True
        assert m["eval"]["evaluated"] is False
        assert m["signature"]["scheme"] == "ed25519"
        v = pkg.validate_package(res["package"], public_key_path=key)
        assert v["ok"] and v["signature_verified"] and v["trusted_key"] is True


def test_base_config_defaults_to_pending_phone_test(tmp_path):
    cfg = adapter.load_base_config()
    assert cfg["shared_base_model"] is None
    assert cfg["selection"] == "pending-phone-test"
    assert cfg["candidates"] == ["qwen3-0.6b", "qwen3-0.8b"]
    with pytest.raises(adapter.AdapterError):
        build(tmp_path, name="nobase")
    p = tmp_path / "base.json"
    p.write_text(json.dumps({"shared_base_model": "qwen3-0.8b", "selection": "phone-test-picked"}))
    res = build(tmp_path, name="cfg", base_config=str(p))
    assert res["base_model"] == "qwen3-0.8b"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"shared_base_model": "qwen3-4b"}))
    with pytest.raises(adapter.AdapterError):
        adapter.load_base_config(str(bad))


def test_non_commercial_and_bad_task_refused(tmp_path):
    with pytest.raises(adapter.AdapterError):
        adapter.resolve_base("xlam-1b")
    with pytest.raises(adapter.AdapterError):
        adapter.resolve_base("Hammer2.1-1.5b")
    with pytest.raises(adapter.AdapterError):
        build(tmp_path, task="SMS Reply", base_model_id="qwen3-0.6b")
    with pytest.raises(adapter.AdapterError):
        build(tmp_path, base_model_id="qwen3-0.6b", license_id="CC-BY-NC-4.0")


def test_secret_in_dataset_fails_closed(tmp_path):
    ds = tmp_path / "leak.jsonl"
    ds.write_text(json.dumps({"messages": [
        {"role": "user", "content": "token ghp_" + "a" * 36},
        {"role": "assistant", "content": "ok"}]}) + "\n")
    with pytest.raises(Exception):
        adapter.build_task_adapter("sms-reply", str(ds), str(tmp_path / "leak"), dry_run=True,
                                   base_model_id="qwen3-0.6b", host_facts=FACTS)
    assert not (tmp_path / "leak" / "package").exists()


def test_unsigned_package_needs_allow_unsigned(tmp_path):
    res = build(tmp_path, base_model_id="qwen3-0.6b")
    assert res["signed"] is False
    assert pkg.validate_package(res["package"])["ok"] is False
    assert pkg.validate_package(res["package"], require_signature=False)["ok"] is True
    assert pkg.validate_package(res["package"], allow_synthetic=False, require_signature=False)["ok"] is False


def test_tampering_is_detected(tmp_path):
    key = gen_key(tmp_path / "sign.pem")
    res = build(tmp_path, base_model_id="qwen3-0.6b", sign_key=key)
    p = res["package"]
    original = manifest(p)
    m = dict(original, task="urgency")
    save_manifest(p, m)
    v = pkg.validate_package(p)
    assert not v["ok"] and any("signature" in e for e in v["errors"])
    save_manifest(p, original)
    with open(os.path.join(p, original["adapter"]["file"]), "ab") as f:
        f.write(b"x")
    v = pkg.validate_package(p)
    assert not v["ok"] and any("adapter hash" in e for e in v["errors"])


def test_wrong_trusted_key_is_refused(tmp_path):
    key = gen_key(tmp_path / "sign.pem")
    other = gen_key(tmp_path / "other.pem")
    res = build(tmp_path, base_model_id="qwen3-0.6b", sign_key=key)
    v = pkg.validate_package(res["package"], public_key_path=other)
    assert not v["ok"] and v["trusted_key"] is False
    pub = tmp_path / "sign.pub"
    subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", str(pub)], check=True)
    assert pkg.validate_package(res["package"], public_key_path=str(pub))["ok"] is True


def test_bad_license_path_and_missing_fields(tmp_path):
    key = gen_key(tmp_path / "sign.pem")
    res = build(tmp_path, base_model_id="qwen3-0.6b", sign_key=key)
    p = res["package"]
    original = manifest(p)
    m = json.loads(json.dumps(original))
    m["license"] = "CC-BY-NC-4.0"
    save_manifest(p, m)
    assert any("license" in e for e in pkg.validate_package(p)["errors"])
    m = json.loads(json.dumps(original))
    m["adapter"]["file"] = "../escape"
    save_manifest(p, m)
    assert any("plain file name" in e for e in pkg.validate_package(p)["errors"])
    m = json.loads(json.dumps(original))
    del m["min_ram_mb"]
    save_manifest(p, m)
    assert any("missing field min_ram_mb" in e for e in pkg.validate_package(p)["errors"])
    m = json.loads(json.dumps(original))
    m["base_model"]["id"] = "Salesforce/xLAM-1b"
    save_manifest(p, m)
    assert any("non-commercial" in e for e in pkg.validate_package(p)["errors"])


def test_sign_key_inside_package_refused_and_never_copied(tmp_path):
    res = build(tmp_path, base_model_id="qwen3-0.6b")
    inside = gen_key(os.path.join(res["package"], "key.pem"))
    with pytest.raises(pkg.PackageError):
        pkg.sign_package(res["package"], inside)
    os.remove(inside)
    key = gen_key(tmp_path / "sign.pem")
    pkg.sign_package(res["package"], key)
    for name in os.listdir(res["package"]):
        with open(os.path.join(res["package"], name), "rb") as f:
            assert b"PRIVATE KEY" not in f.read()


def test_local_base_model_is_hashed(tmp_path):
    base = tmp_path / "base.gguf"
    base.write_bytes(b"GGUF synthetic")
    res = build(tmp_path, base_model_id="qwen3-0.6b", base_model_path=str(base))
    m = manifest(res["package"])
    assert m["base_model"]["hash_source"] == "file"
    assert m["base_model"]["sha256"] == pkg.sha256_file(str(base))


def test_real_run_without_trainer_fails_closed(tmp_path):
    ds = write_dataset(tmp_path / "sms.jsonl")
    base = tmp_path / "base.gguf"
    base.write_bytes(b"GGUF synthetic")
    with pytest.raises(Exception):
        adapter.build_task_adapter("sms-reply", ds, str(tmp_path / "real"), dry_run=False,
                                   base_model_id="qwen3-0.6b", base_model_path=str(base), host_facts=FACTS)


def run_cli(args, cli=ARCH_CLI):
    return subprocess.run([sys.executable, cli] + args, capture_output=True, text=True, timeout=60)


def test_cli_dry_run_sign_and_validate(tmp_path):
    ds = write_dataset(tmp_path / "sms.jsonl")
    key = gen_key(tmp_path / "sign.pem")
    r = run_cli(["adapter", "build", "--task", "sms-reply", "--dataset", ds, "--output", str(tmp_path / "o"),
                 "--dry-run", "--base-model-id", "qwen3-0.6b", "--sign-key", key] + HOST)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["ok"] is True
    r = run_cli(["package", "validate", str(tmp_path / "o" / "package"), "--trusted-key", key])
    assert r.returncode == 0, r.stderr
    r = run_cli(["adapter", "config"])
    assert json.loads(r.stdout)["shared_base_model"] is None


def test_debian_copies_match_arch():
    for name in ("model_package.py", "task_adapter.py", "finetune_cli.py"):
        with open(os.path.join(ARCH_LIB, name), "rb") as a, open(os.path.join(DEB_LIB, name), "rb") as d:
            assert a.read() == d.read(), name
