"""Input/result artifacts for the Linux worker, over the coordinator's existing artifact endpoints.

Inputs are downloaded only for an attempt the coordinator assigned to this worker (the coordinator checks that the
attempt lists them), into a private per-attempt staging directory, and kept only if their size and SHA-256 match the
assignment. Nothing is ever written outside that directory, and files are opened without following symlinks.
"""
import hashlib
import os
import re
import shutil
import stat
from pathlib import Path

NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")          # same rule as protocol.validate_artifact_ref
ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_INPUTS = 8
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_TOTAL_INPUT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024 * 1024


class ArtifactError(RuntimeError):
    pass


def check_refs(refs):
    """Validate the `inputs` list of an assignment before any byte is fetched."""
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_INPUTS:
        raise ArtifactError(f"Expected 1..{MAX_INPUTS} input artifacts")
    names, total = set(), 0
    for r in refs:
        if (not isinstance(r, dict) or not isinstance(r.get("name"), str) or not NAME_RE.fullmatch(r["name"])
                or r["name"] in (".", "..") or not isinstance(r.get("artifact_id"), str)
                or not ARTIFACT_ID_RE.fullmatch(r["artifact_id"]) or not isinstance(r.get("sha256"), str)
                or not SHA_RE.fullmatch(r["sha256"]) or type(r.get("size")) is not int
                or not 0 <= r["size"] <= MAX_INPUT_BYTES):
            raise ArtifactError("Input artifact reference is malformed or over 16 MiB")
        if r["name"] in names:
            raise ArtifactError("Duplicate input artifact name")
        names.add(r["name"])
        total += r["size"]
    if total > MAX_TOTAL_INPUT_BYTES:
        raise ArtifactError("Input artifacts exceed 64 MiB in total")
    return refs


def staging_root(journal_dir):
    return Path(journal_dir) / "staging"


def attempt_dir(journal_dir, job, n):
    tag = hashlib.sha256(f"{job}\0{n}".encode()).hexdigest()[:32]
    return staging_root(journal_dir) / tag


def _private_dir(path):
    path.mkdir(mode=0o700, parents=False, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise ArtifactError("Staging directory must be private, owned and not a symlink")
    return path


def fresh_attempt_dir(journal_dir, job, n):
    _private_dir(staging_root(journal_dir))
    d = attempt_dir(journal_dir, job, n)
    discard(d)                       # a previous interrupted staging is never trusted
    return _private_dir(d)


def discard(path):
    p = Path(path)
    if p.is_symlink():
        p.unlink()
    elif p.exists():
        shutil.rmtree(p)             # fd-based on Linux: does not follow symlinks inside


def discard_all(journal_dir):
    discard(staging_root(journal_dir))


def write_verified(directory, name, chunks, size, sha256):
    """Write `chunks` to directory/name (new file, no symlink), then keep it only if size and SHA-256 match."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        h, got, ok = hashlib.sha256(), 0, False
        try:
            with os.fdopen(out, "wb") as f:
                for chunk in chunks:
                    got += len(chunk)
                    if got > size:
                        raise ArtifactError("Input artifact is larger than announced")
                    h.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            if got != size or h.hexdigest() != sha256:
                raise ArtifactError("Input artifact size or SHA-256 mismatch; discarded")
            ok = True
        finally:
            if not ok:
                try:
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
    finally:
        os.close(fd)


def read_staged(directory, name, limit):
    """Read a staged input (regular, single-link file, no symlink) up to `limit` bytes."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in (".", ".."):
        raise ArtifactError("Expected the name of one of this job's input artifacts")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        raise ArtifactError("No input artifact with that name")
    finally:
        os.close(fd)
    with os.fdopen(f, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            raise ArtifactError(f"Input artifact must be a regular file of at most {limit} bytes")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ArtifactError("Input artifact grew while reading")
    return data


def output_ref(name, data):
    if not NAME_RE.fullmatch(name) or len(data) > MAX_OUTPUT_BYTES:
        raise ArtifactError("Output artifact name or size not allowed")
    return {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
