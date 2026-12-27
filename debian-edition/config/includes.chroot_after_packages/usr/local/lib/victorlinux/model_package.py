"""Signed model package format for fleet task adapters (victorious-model-package v1).

A package is a directory holding `manifest.json` and one adapter file. The manifest
names the base model (id and SHA-256), the adapter (file and SHA-256), the task, the
license, the minimum phone RAM, eval scores, and a signature block.

Signature scheme: Ed25519 (public-key). The signature covers the canonical JSON of the
manifest with the `signature` block removed. The manifest stores only the signer's
public key and the signature, both base64. Private keys are never written into a
package and are never kept in the repository; signing takes a key file path that the
owner keeps outside the tree.

Verification uses the local `openssl` binary (Ed25519 `pkeyutl`). Standard library
only otherwise. Nothing is downloaded.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile

FORMAT = "victorious-model-package"
VERSION = 1
SCHEME = "ed25519"
MANIFEST = "manifest.json"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_ADAPTER_BYTES = 2 * 1024 * 1024 * 1024

TASK_RE = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
BASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# Licenses cleared for fleet use. Non-commercial model licenses are refused.
ALLOWED_LICENSES = frozenset({"Apache-2.0", "MIT", "BSD-3-Clause"})
BLOCKED_BASE_MARKERS = ("xlam", "hammer")

REQUIRED = (
    "format", "version", "task", "base_model", "adapter", "license",
    "min_ram_mb", "eval", "synthetic", "signature",
)


class PackageError(ValueError):
    """Package refused, invalid, or signature check failed."""


def canonical_bytes(manifest):
    """Canonical JSON bytes that the signature covers (manifest without signature)."""
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _openssl():
    exe = shutil.which("openssl")
    if not exe:
        raise PackageError("openssl is required for Ed25519 signatures and was not found")
    return exe


def _run(args, cwd=None):
    try:
        return subprocess.run(args, cwd=cwd, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PackageError(f"openssl failed: {e}") from e


def public_key_from_private(private_key_path):
    """Return the raw 32-byte Ed25519 public key for a PEM private key."""
    if not private_key_path or not os.path.isfile(private_key_path):
        raise PackageError("Signing key file not found")
    with tempfile.TemporaryDirectory() as d:
        der = os.path.join(d, "pub.der")
        r = _run([_openssl(), "pkey", "-in", os.path.abspath(private_key_path), "-pubout", "-outform", "DER", "-out", der])
        if r.returncode != 0:
            raise PackageError("Signing key is not a readable private key")
        raw = open(der, "rb").read()
    if len(raw) != 44:
        raise PackageError("Signing key is not Ed25519")
    return raw[-32:]


def _sign(private_key_path, data):
    with tempfile.TemporaryDirectory() as d:
        msg = os.path.join(d, "msg")
        sig = os.path.join(d, "sig")
        with open(msg, "wb") as f:
            f.write(data)
        r = _run([_openssl(), "pkeyutl", "-sign", "-inkey", os.path.abspath(private_key_path),
                  "-rawin", "-in", msg, "-out", sig])
        if r.returncode != 0:
            raise PackageError("Ed25519 signing failed")
        return open(sig, "rb").read()


def _verify(public_raw, signature, data):
    # SubjectPublicKeyInfo prefix for Ed25519.
    spki = bytes.fromhex("302a300506032b6570032100") + public_raw
    with tempfile.TemporaryDirectory() as d:
        pub = os.path.join(d, "pub.der")
        msg = os.path.join(d, "msg")
        sig = os.path.join(d, "sig")
        open(pub, "wb").write(spki)
        open(msg, "wb").write(data)
        open(sig, "wb").write(signature)
        r = _run([_openssl(), "pkeyutl", "-verify", "-pubin", "-inkey", pub, "-keyform", "DER",
                  "-rawin", "-in", msg, "-sigfile", sig])
        return r.returncode == 0


def _b64d(value, what):
    try:
        return base64.b64decode(value, validate=True)
    except Exception as e:
        raise PackageError(f"{what} is not valid base64") from e


def build_manifest(task, base_model_id, base_model_sha256, adapter_file, adapter_sha256,
                   license_id, min_ram_mb, eval_scores=None, synthetic=False, base_hash_source="file"):
    return {
        "format": FORMAT,
        "version": VERSION,
        "task": task,
        "base_model": {"id": base_model_id, "sha256": base_model_sha256, "hash_source": base_hash_source},
        "adapter": {"file": adapter_file, "sha256": adapter_sha256, "kind": "lora"},
        "license": license_id,
        "min_ram_mb": int(min_ram_mb),
        "eval": {"evaluated": bool(eval_scores) and not synthetic, "scores": dict(eval_scores or {})},
        "synthetic": bool(synthetic),
        "signature": None,
    }


def write_manifest(package_dir, manifest):
    path = os.path.join(package_dir, MANIFEST)
    tmp = path + f".tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    return path


def read_manifest(package_dir):
    path = os.path.join(package_dir, MANIFEST)
    if not os.path.isfile(path):
        raise PackageError("manifest.json is missing")
    if os.path.getsize(path) > MAX_MANIFEST_BYTES:
        raise PackageError("manifest.json is too large")
    try:
        with open(path, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError) as e:
        raise PackageError("manifest.json is not valid JSON") from e
    if not isinstance(manifest, dict):
        raise PackageError("manifest.json must be an object")
    return manifest


def _check_structure(package_dir, manifest):
    errors = []
    for key in REQUIRED:
        if key not in manifest:
            errors.append(f"missing field {key}")
    extra = sorted(set(manifest) - set(REQUIRED))
    if extra:
        errors.append("unknown fields: " + ", ".join(extra))
    if errors:
        return errors
    if manifest["format"] != FORMAT:
        errors.append("format is not " + FORMAT)
    if manifest["version"] != VERSION:
        errors.append(f"unsupported version {manifest['version']!r}")
    task = manifest["task"]
    if not isinstance(task, str) or not TASK_RE.match(task):
        errors.append("task must be lowercase letters, digits and dashes")
    base = manifest["base_model"]
    if not isinstance(base, dict) or set(base) != {"id", "sha256", "hash_source"}:
        errors.append("base_model must have id, sha256 and hash_source")
    else:
        bid = base["id"]
        if not isinstance(bid, str) or not BASE_ID_RE.match(bid):
            errors.append("base_model.id is invalid")
        elif any(m in bid.lower() for m in BLOCKED_BASE_MARKERS):
            errors.append("base model is under a non-commercial license and is not allowed")
        if not isinstance(base["sha256"], str) or not SHA_RE.match(base["sha256"]):
            errors.append("base_model.sha256 must be 64 lowercase hex characters")
        if base["hash_source"] not in ("file", "id-only-dry-run"):
            errors.append("base_model.hash_source must be file or id-only-dry-run")
        elif base["hash_source"] == "id-only-dry-run" and manifest.get("synthetic") is not True:
            errors.append("only a synthetic dry-run package may use an id-only base hash")
    lic = manifest["license"]
    if lic not in ALLOWED_LICENSES:
        errors.append(f"license {lic!r} is not cleared (allowed: {', '.join(sorted(ALLOWED_LICENSES))})")
    ram = manifest["min_ram_mb"]
    if not isinstance(ram, int) or isinstance(ram, bool) or ram <= 0 or ram > 65536:
        errors.append("min_ram_mb must be a positive integer")
    ev = manifest["eval"]
    if not isinstance(ev, dict) or set(ev) != {"evaluated", "scores"} or not isinstance(ev.get("scores"), dict):
        errors.append("eval must have evaluated and scores")
    else:
        for name, score in ev["scores"].items():
            if not isinstance(score, (int, float)) or isinstance(score, bool) or not 0 <= score <= 1:
                errors.append(f"eval score {name!r} must be a number from 0 to 1")
    if not isinstance(manifest["synthetic"], bool):
        errors.append("synthetic must be true or false")
    ad = manifest["adapter"]
    if not isinstance(ad, dict) or set(ad) != {"file", "sha256", "kind"}:
        errors.append("adapter must have file, sha256 and kind")
        return errors
    fname = ad["file"]
    if not isinstance(fname, str) or not FILE_RE.match(fname):
        errors.append("adapter.file must be a plain file name inside the package")
        return errors
    if ad["kind"] != "lora":
        errors.append("adapter.kind must be lora")
    apath = os.path.join(package_dir, fname)
    if os.path.islink(apath) or not os.path.isfile(apath):
        errors.append("adapter file is missing")
    elif os.path.getsize(apath) > MAX_ADAPTER_BYTES:
        errors.append("adapter file is too large")
    elif not isinstance(ad["sha256"], str) or sha256_file(apath) != ad["sha256"]:
        errors.append("adapter hash does not match the adapter file")
    return errors


def sign_package(package_dir, private_key_path):
    """Sign manifest.json in place. The private key is read, never copied."""
    package_dir = os.path.abspath(package_dir)
    key = os.path.abspath(private_key_path or "")
    if key.startswith(package_dir + os.sep):
        raise PackageError("Signing key must live outside the package")
    manifest = read_manifest(package_dir)
    errors = _check_structure(package_dir, manifest)
    if errors:
        raise PackageError("Cannot sign an invalid package: " + "; ".join(errors))
    pub = public_key_from_private(key)
    sig = _sign(key, canonical_bytes(manifest))
    manifest["signature"] = {
        "scheme": SCHEME,
        "public_key": base64.b64encode(pub).decode("ascii"),
        "key_id": hashlib.sha256(pub).hexdigest()[:16],
        "value": base64.b64encode(sig).decode("ascii"),
    }
    write_manifest(package_dir, manifest)
    return {"signed": True, "key_id": manifest["signature"]["key_id"], "scheme": SCHEME}


def validate_package(package_dir, public_key_path=None, require_signature=True, allow_synthetic=True):
    """Validate structure, hashes, license and signature. Returns a report; never raises for bad packages."""
    report = {"ok": False, "errors": [], "signed": False, "signature_verified": False, "trusted_key": None}
    try:
        manifest = read_manifest(package_dir)
    except PackageError as e:
        report["errors"].append(str(e))
        return report
    errors = _check_structure(package_dir, manifest)
    if manifest.get("synthetic") is True and not allow_synthetic:
        errors.append("synthetic dry-run package refused")
    sig = manifest.get("signature")
    if sig is None:
        if require_signature:
            errors.append("package is not signed")
    elif not isinstance(sig, dict) or set(sig) != {"scheme", "public_key", "key_id", "value"}:
        errors.append("signature block must have scheme, public_key, key_id and value")
    else:
        report["signed"] = True
        try:
            if sig["scheme"] != SCHEME:
                raise PackageError("unsupported signature scheme")
            pub = _b64d(sig["public_key"], "signature public_key")
            value = _b64d(sig["value"], "signature value")
            if len(pub) != 32 or len(value) != 64:
                raise PackageError("signature key or value has the wrong length")
            if sig["key_id"] != hashlib.sha256(pub).hexdigest()[:16]:
                raise PackageError("signature key_id does not match the public key")
            if not _verify(pub, value, canonical_bytes(manifest)):
                raise PackageError("signature does not verify")
            report["signature_verified"] = True
            if public_key_path:
                trusted = public_key_from_private(public_key_path) if _is_private(public_key_path) else _public_raw(public_key_path)
                report["trusted_key"] = trusted == pub
                if trusted != pub:
                    errors.append("package was signed by a different key than the trusted key")
        except PackageError as e:
            errors.append(str(e))
    if public_key_path and sig is None:
        errors.append("trusted key given but package is not signed")
    report["errors"] = errors
    report["ok"] = not errors
    if not errors:
        report["task"] = manifest["task"]
        report["base_model"] = manifest["base_model"]["id"]
        report["synthetic"] = manifest["synthetic"]
    return report


def _is_private(path):
    try:
        with open(path, "rb") as f:
            return b"PRIVATE KEY" in f.read(4096)
    except OSError as e:
        raise PackageError("Trusted key file not readable") from e


def _public_raw(path):
    if not path or not os.path.isfile(path):
        raise PackageError("Trusted key file not found")
    with tempfile.TemporaryDirectory() as d:
        der = os.path.join(d, "pub.der")
        r = _run([_openssl(), "pkey", "-pubin", "-in", os.path.abspath(path), "-outform", "DER", "-out", der])
        if r.returncode != 0:
            raise PackageError("Trusted key is not a readable public key")
        raw = open(der, "rb").read()
    if len(raw) != 44:
        raise PackageError("Trusted key is not Ed25519")
    return raw[-32:]
