"""Owner-local allowlisted development jobs inside a prepared workspace.

No general remote code execution API, no shell, no coordinator wiring, and no
provider credentials. The owner runs a named profile against a workspace that
`dev_workspace` already prepared. Network isolation is required unless the
owner explicitly opts into unsandboxed local testing.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import resource
import signal
import stat
import subprocess
import sys
import threading
import time

from victorfleet.dev_workspace import COMMIT_ID, TASK_ID

GIT_CANDIDATES = ("/usr/bin/git", "/bin/git")
PYTHON_CANDIDATES = ("/usr/bin/python3", "/usr/bin/python")
BWRAP_CANDIDATES = ("/usr/bin/bwrap", "/bin/bwrap")
UNSHARE_CANDIDATES = ("/usr/bin/unshare", "/bin/unshare")
TRUE_CANDIDATES = ("/bin/true", "/usr/bin/true")

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 300
MAX_OUTPUT_BYTES = 64 * 1024
MAX_METADATA_BYTES = 8192
MAX_EXTRA_ARGS = 32
MAX_ARG_LENGTH = 256
DEFAULT_FSIZE_BYTES = 16 * 1024 * 1024
JOBS_DIR_NAME = "jobs"

SHELL_METACHARS = frozenset(" \t\r\n;&|<>$`\\\"'(){}[]!*?#~")
SAFE_ARG = re.compile(r"[A-Za-z0-9._/=:@+-]+")
SAFE_KEYWORD = re.compile(r"[A-Za-z0-9_.=+-]+")
MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b[@-Z\\-_]"
)
GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}\b")
SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
GITHUB_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}\b")
AWS_KEY_ID_RE = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")
# Other well-known token shapes: Slack (xox?-), GitLab personal access (glpat-), npm (npm_ + 36), Google API key (AIza + 35),
# and a JSON Web Token (three dot-separated base64url parts, the first two starting "eyJ" = '{"').
SERVICE_TOKEN_RE = re.compile(
    r"\bxox[abeoprs]-[A-Za-z0-9-]{8,}"
    r"|\bglpat-[A-Za-z0-9_-]{8,}"
    r"|\bnpm_[A-Za-z0-9]{36}\b"
    r"|\bAIza[A-Za-z0-9_-]{35}\b"
    r"|\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"
)
# "Authorization: Basic <base64 of user:password>"; the header name is required so the plain words "Basic usage" are left alone.
BASIC_AUTH_RE = re.compile(r"(?i)(\bAuthorization\s*:\s*Basic\s+)[A-Za-z0-9+/=_-]+")
# A password or token placed before the host in a URL ("https://user:secret@host/...").
URL_CREDENTIALS_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]*:[^\s/@]+@")
BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+=/]+")
# "NAME=value" where NAME contains password, secret, token, api key, private key or credential.
# Only "=" is matched ("token: expected" in an error message is left alone). Quoted values may hold spaces. A quote that is
# never closed (the output cap cut the line, or the program printed it that way) runs to the end of the line, and an unquoted
# value runs to the next whitespace even through a stray quote, so no part of the value is left behind.
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:passw(?:or)?d|passwd|secret|token|api[_-]?key|private[_-]?key|credential)"
    r"[A-Za-z0-9_.-]*\s*=\s*)(?!\[REDACTED)(\"[^\"\n]*\"?|'[^'\n]*'?|\S+)"
)
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
# Output is capped before it is sanitized, so a key block or token can be cut off at the cap.
# An unterminated key block is redacted to the end of the text; a token prefix at the very end is too.
PRIVATE_KEY_OPEN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*\Z", re.DOTALL)
TRAILING_TOKEN_RE = re.compile(r"\b(?:(?:ghp|gho|ghu|ghs|ghr)_|sk-|glpat-|xox[abeoprs]-)[A-Za-z0-9_-]*\Z")

PYTEST_FLAGS = frozenset({
    "-q", "-v", "-vv", "-x", "-s",
    "--disable-warnings", "--tb=short", "--tb=line", "--tb=no", "--tb=long",
})
UNITTEST_FLAGS = frozenset({"-v", "-q", "-f", "-b", "--verbose", "--quiet", "--failfast"})


class JobError(RuntimeError):
    pass


def _which_abs(candidates):
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _require_non_root():
    if os.geteuid() == 0:
        raise JobError("Refusing to run development jobs as root")


def _lstat_owned(path, *, directory, private=False, max_size=None):
    try:
        info = path.lstat()
    except OSError as exc:
        raise JobError("Workspace path is missing or unreadable") from exc
    if stat.S_ISLNK(info.st_mode):
        raise JobError("Workspace paths must not be symlinks")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise JobError("Expected an owner-controlled directory")
    elif not stat.S_ISREG(info.st_mode):
        raise JobError("Expected an owner-controlled regular file")
    if info.st_uid != os.getuid():
        raise JobError("Workspace paths must be owned by the current user")
    if private:
        if directory:
            if stat.S_IMODE(info.st_mode) != 0o700:
                raise JobError("Workspace must be private (0700)")
        elif info.st_mode & 0o077:
            raise JobError("Workspace metadata must be private (0600)")
    elif info.st_mode & 0o022:
        raise JobError("Workspace paths must not be group- or world-writable")
    if max_size is not None and info.st_size > max_size:
        raise JobError("Workspace metadata exceeds the size limit")
    return info


def validate_workspace(workspace):
    """Return a validated workspace record. Fail closed on any unsafe path."""
    _require_non_root()
    workspace = Path(workspace).expanduser()
    if not workspace.is_absolute():
        workspace = Path.cwd() / workspace
    workspace = Path(os.path.abspath(workspace))
    _lstat_owned(workspace, directory=True, private=True)
    metadata_path = workspace / "workspace.json"
    _lstat_owned(metadata_path, directory=False, private=True, max_size=MAX_METADATA_BYTES)
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise JobError("Invalid workspace metadata") from exc
    if not isinstance(metadata, dict) or metadata.get("schema") != 1:
        raise JobError("Workspace metadata schema is not supported")
    task = metadata.get("task")
    base = metadata.get("base_commit")
    checkout_field = metadata.get("checkout")
    if not isinstance(task, str) or not TASK_ID.fullmatch(task):
        raise JobError("Workspace task identifier is invalid")
    if not isinstance(base, str) or not COMMIT_ID.fullmatch(base):
        raise JobError("Workspace base commit is invalid")
    checkout = workspace / "checkout"
    home = workspace / "home"
    git_dir = checkout / ".git"
    if checkout_field != str(checkout):
        raise JobError("Workspace checkout path does not match this directory")
    for directory in (checkout, home, git_dir):
        _lstat_owned(directory, directory=True)
    resolved_workspace = workspace.resolve(strict=True)
    resolved_checkout = checkout.resolve(strict=True)
    try:
        resolved_checkout.relative_to(resolved_workspace)
    except ValueError as exc:
        raise JobError("Checkout path is outside the workspace") from exc
    if resolved_checkout == resolved_workspace:
        raise JobError("Checkout path is outside the workspace")
    return {
        "workspace": resolved_workspace,
        "checkout": resolved_checkout,
        "home": home.resolve(strict=True),
        "task": task,
        "base_commit": base,
        "metadata": metadata,
    }


def _reject_unsafe_arg(arg, checkout):
    if not isinstance(arg, str) or not arg or len(arg) > MAX_ARG_LENGTH:
        raise JobError("Job argument is empty or too long")
    if arg in {"-c", "--eval", "--command", "-e"} or arg.startswith("-c") or arg.startswith("--eval"):
        raise JobError("Rejected disallowed interpreter or eval flag")
    if ".." in arg or arg.startswith("/") or arg.startswith("~"):
        raise JobError("Rejected path traversal or absolute path")
    if any(char in SHELL_METACHARS for char in arg):
        raise JobError("Rejected shell metacharacters in job argument")
    if not SAFE_ARG.fullmatch(arg) and not arg.startswith("-"):
        raise JobError("Rejected job argument characters")
    if arg.startswith("-"):
        return
    candidate = (checkout / arg).resolve()
    try:
        candidate.relative_to(checkout)
    except ValueError as exc:
        raise JobError("Job argument resolves outside the workspace checkout") from exc


def _require_relative_target(arg, checkout, *, suffixes=None, module_ok=False):
    _reject_unsafe_arg(arg, checkout)
    if arg.startswith("-"):
        raise JobError("Expected a relative path or module name")
    target = checkout / arg
    if target.exists():
        resolved = target.resolve()
        try:
            resolved.relative_to(checkout)
        except ValueError as exc:
            raise JobError("Job argument resolves outside the workspace checkout") from exc
        if suffixes and resolved.is_file() and resolved.suffix not in suffixes:
            raise JobError("Job argument has a disallowed file type")
        return arg
    if module_ok and MODULE_NAME.fullmatch(arg):
        return arg
    raise JobError("Job argument is not a path inside the checkout")


def list_profiles():
    return {
        "git-status": {
            "kind": "read-only",
            "summary": "Show git status for the prepared checkout",
            "extra_args": False,
        },
        "git-diff-stat": {
            "kind": "read-only",
            "summary": "Show git diff --stat against the working tree",
            "extra_args": False,
        },
        "pytest": {
            "kind": "test",
            "summary": "Run pytest on relative paths inside the checkout",
            "extra_args": True,
        },
        "unittest": {
            "kind": "test",
            "summary": "Run unittest on relative modules or files inside the checkout",
            "extra_args": True,
        },
        "python-compile": {
            "kind": "check",
            "summary": "Byte-compile relative Python files inside the checkout",
            "extra_args": True,
        },
    }


def build_argv(profile, extra_args, checkout):
    profiles = list_profiles()
    if profile not in profiles:
        raise JobError("Unknown job profile")
    extra_args = list(extra_args or [])
    if len(extra_args) > MAX_EXTRA_ARGS:
        raise JobError("Too many extra arguments")
    git = _which_abs(GIT_CANDIDATES)
    python = _which_abs(PYTHON_CANDIDATES)
    git_prefix = None
    if git is not None:
        git_prefix = [
            git, "--no-replace-objects",
            "-c", "core.hooksPath=/dev/null",
            "-c", "protocol.allow=never",
            "-c", "protocol.file.allow=never",
            "-c", "submodule.recurse=false",
            "-C", str(checkout),
        ]
    if profile == "git-status":
        if extra_args:
            raise JobError("git-status does not accept extra arguments")
        if git_prefix is None:
            raise JobError("git is not available at a fixed system path")
        return git_prefix + ["status", "--porcelain=v1", "--untracked-files=normal", "--no-renames"]
    if profile == "git-diff-stat":
        if extra_args:
            raise JobError("git-diff-stat does not accept extra arguments")
        if git_prefix is None:
            raise JobError("git is not available at a fixed system path")
        return git_prefix + [
            "diff", "--stat", "--no-ext-diff", "--no-textconv", "--no-renames",
            "--ignore-submodules=all", "--no-color", "--",
        ]
    if python is None:
        raise JobError("python is not available at a fixed system path")
    if profile == "pytest":
        argv = [python, "-m", "pytest", "-p", "no:cacheprovider"]
        saw_target = False
        index = 0
        while index < len(extra_args):
            arg = extra_args[index]
            if arg == "-k":
                if index + 1 >= len(extra_args) or not SAFE_KEYWORD.fullmatch(extra_args[index + 1]):
                    raise JobError("pytest -k requires a simple keyword expression")
                argv.extend(["-k", extra_args[index + 1]])
                index += 2
                continue
            if arg in PYTEST_FLAGS:
                argv.append(arg)
                index += 1
                continue
            argv.append(_require_relative_target(arg, checkout, suffixes={".py"}))
            saw_target = True
            index += 1
        if not saw_target:
            argv.append(".")
        return argv
    if profile == "unittest":
        argv = [python, "-m", "unittest"]
        saw_target = False
        for arg in extra_args:
            if arg in UNITTEST_FLAGS:
                argv.append(arg)
                continue
            argv.append(_require_relative_target(arg, checkout, suffixes={".py"}, module_ok=True))
            saw_target = True
        if not saw_target:
            argv.extend(["discover", "-s", ".", "-p", "test*.py"])
        return argv
    if profile == "python-compile":
        if not extra_args:
            raise JobError("python-compile requires at least one relative .py file")
        argv = [python, "-m", "py_compile"]
        for arg in extra_args:
            argv.append(_require_relative_target(arg, checkout, suffixes={".py"}))
        return argv
    raise JobError("Unknown job profile")


def _run_probe(argv, timeout=5):
    try:
        completed = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False, start_new_session=True,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
    except FileNotFoundError:
        return False, "binary is not executable"
    except subprocess.TimeoutExpired:
        return False, "probe timed out"
    except OSError as exc:
        return False, "probe failed: " + exc.__class__.__name__
    if completed.returncode == 0:
        return True, "probe succeeded"
    err = completed.stderr.decode("utf-8", "replace").strip().splitlines()
    detail = err[-1] if err else "exit " + str(completed.returncode)
    return False, detail[:200]


def probe_sandbox():
    """Report whether a network-isolated sandbox actually works on this host."""
    true_bin = _which_abs(TRUE_CANDIDATES)
    report = {
        "bwrap": {"path": None, "present": False, "works": False, "reason": "not probed"},
        "unshare_rn": {"path": None, "present": False, "works": False, "reason": "not probed"},
        "unshare_Urn": {"path": None, "present": False, "works": False, "reason": "not probed"},
        "network_isolation_available": False,
        "preferred": None,
        "notes": [],
    }
    if true_bin is None:
        report["notes"].append("No /bin/true or /usr/bin/true available for sandbox probes")
        return report

    bwrap = _which_abs(BWRAP_CANDIDATES)
    report["bwrap"]["path"] = bwrap
    report["bwrap"]["present"] = bwrap is not None
    if bwrap is None:
        report["bwrap"]["reason"] = "bwrap is not installed at /usr/bin/bwrap or /bin/bwrap"
    else:
        argv = [
            bwrap, "--unshare-net", "--die-with-parent", "--ro-bind", "/usr", "/usr",
            "--ro-bind-try", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
            "--ro-bind-try", "/bin", "/bin", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", true_bin,
        ]
        works, reason = _run_probe(argv)
        if not works:
            # Merged-/usr hosts often need /bin as a symlink rather than a bind.
            argv = [
                bwrap, "--unshare-net", "--die-with-parent",
                "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                "--symlink", "usr/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
                "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", true_bin,
            ]
            works, reason = _run_probe(argv)
        report["bwrap"]["works"] = works
        report["bwrap"]["reason"] = (
            "bwrap --unshare-net executed /bin/true" if works
            else "bwrap is present but --unshare-net failed: " + reason
        )

    unshare = _which_abs(UNSHARE_CANDIDATES)
    for key, flags in (("unshare_rn", ["-rn"]), ("unshare_Urn", ["-Urn"])):
        report[key]["path"] = unshare
        report[key]["present"] = unshare is not None
        if unshare is None:
            report[key]["reason"] = "unshare is not installed at /usr/bin/unshare or /bin/unshare"
            continue
        works, reason = _run_probe([unshare, *flags, "--", true_bin])
        report[key]["works"] = works
        label = "unshare " + " ".join(flags)
        report[key]["reason"] = (
            label + " executed /bin/true" if works
            else label + " failed: " + reason
        )

    if report["bwrap"]["works"]:
        report["preferred"] = "bwrap"
        report["network_isolation_available"] = True
    elif report["unshare_Urn"]["works"]:
        report["preferred"] = "unshare-Urn"
        report["network_isolation_available"] = True
        report["notes"].append(
            "unshare isolates the network namespace only; it is not a filesystem sandbox"
        )
    elif report["unshare_rn"]["works"]:
        report["preferred"] = "unshare-rn"
        report["network_isolation_available"] = True
        report["notes"].append(
            "unshare isolates the network namespace only; it is not a filesystem sandbox"
        )
    else:
        report["notes"].append(
            "No working network-isolated sandbox; jobs fail closed unless "
            "--allow-unsandboxed-local is set"
        )
    if not report["bwrap"]["present"]:
        report["notes"].append("bubblewrap is not packaged in the current Arch, Debian or Pi lists")
    return report


def _clean_env(home, checkout):
    cache = home / ".cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "XDG_CACHE_HOME": str(cache),
        "LC_ALL": "C",
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PROTOCOL_FROM_USER": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(checkout),
        "PYTHONNOUSERSITE": "1",
    }


def _bwrap_argv(bwrap, workspace, checkout, command, env):
    argv = [
        bwrap, "--unshare-net", "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind-try", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--ro-bind-try", "/bin", "/bin",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--bind", str(workspace), str(workspace),
        "--chdir", str(checkout),
        "--clearenv",
    ]
    # Merged-/usr fallback is applied by the caller if this form cannot start.
    for key, value in env.items():
        argv.extend(["--setenv", key, value])
    argv.append("--")
    argv.extend(command)
    return argv


def _bwrap_merged_usr_argv(bwrap, workspace, checkout, command, env):
    argv = [
        bwrap, "--unshare-net", "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--bind", str(workspace), str(workspace),
        "--chdir", str(checkout),
        "--clearenv",
    ]
    for key, value in env.items():
        argv.extend(["--setenv", key, value])
    argv.append("--")
    argv.extend(command)
    return argv


def _wrap_command(command, workspace, checkout, env, probe, allow_unsandboxed_local):
    if probe["preferred"] == "bwrap":
        bwrap = probe["bwrap"]["path"]
        return _bwrap_argv(bwrap, workspace, checkout, command, env), "bwrap", True
    if probe["preferred"] == "unshare-Urn":
        unshare = probe["unshare_Urn"]["path"]
        return [unshare, "-Urn", "--", *command], "unshare-Urn", True
    if probe["preferred"] == "unshare-rn":
        unshare = probe["unshare_rn"]["path"]
        return [unshare, "-rn", "--", *command], "unshare-rn", True
    if allow_unsandboxed_local:
        return list(command), "none", False
    reasons = [
        probe["bwrap"]["reason"],
        probe["unshare_Urn"]["reason"],
        probe["unshare_rn"]["reason"],
    ]
    raise JobError(
        "Network-isolated sandbox is required and unavailable: " + "; ".join(reasons)
    )


def sanitize_output(data):
    if isinstance(data, bytes):
        text = data.decode("utf-8", "replace")
    else:
        text = str(data)
    text = ANSI_RE.sub("", text)
    text = PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    text = PRIVATE_KEY_OPEN_RE.sub("[REDACTED PRIVATE KEY]", text)
    text = TRAILING_TOKEN_RE.sub("[REDACTED TOKEN]", text)
    text = GITHUB_TOKEN_RE.sub("[REDACTED TOKEN]", text)
    text = SK_TOKEN_RE.sub("[REDACTED TOKEN]", text)
    text = GITHUB_PAT_RE.sub("[REDACTED TOKEN]", text)
    text = AWS_KEY_ID_RE.sub("[REDACTED TOKEN]", text)
    text = SERVICE_TOKEN_RE.sub("[REDACTED TOKEN]", text)
    text = BASIC_AUTH_RE.sub(r"\1[REDACTED]", text)
    text = URL_CREDENTIALS_RE.sub(r"\1[REDACTED]@", text)
    text = BEARER_RE.sub("Bearer [REDACTED]", text)
    text = SECRET_ASSIGNMENT_RE.sub(r"\1[REDACTED]", text)
    cleaned = []
    for char in text:
        if char in "\n\t" or (ord(char) >= 32 and char != "\x7f"):
            cleaned.append(char)
    return "".join(cleaned)


def _read_capped(stream, cap, sink):
    total = 0
    truncated = False
    chunks = []
    try:
        while True:
            data = stream.read(8192)
            if not data:
                break
            if total < cap:
                take = data[: cap - total]
                chunks.append(take)
                total += len(take)
                if len(data) > len(take):
                    truncated = True
            else:
                truncated = True
    finally:
        sink["data"] = b"".join(chunks)
        sink["truncated"] = truncated


def _iter_proc_parents():
    try:
        names = os.listdir("/proc")
    except OSError:
        return
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/" + name + "/stat", encoding="ascii") as stream:
                stat_line = stream.read()
        except OSError:
            continue
        close = stat_line.rfind(")")
        if close < 0:
            continue
        fields = stat_line[close + 2 :].split()
        if len(fields) < 3:
            continue
        yield int(name), int(fields[1]), int(fields[2])


def _kill_pid(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _kill_group(proc):
    if proc.pid is None:
        return
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        try:
            proc.kill()
        except OSError:
            pass
    # bwrap --new-session or a child setsid() can leave processes outside the
    # original group; kill remaining descendants and group members as well.
    descendants = []
    group_members = []
    parents = list(_iter_proc_parents() or [])
    children = {}
    for pid, ppid, member_pgid in parents:
        children.setdefault(ppid, []).append(pid)
        if member_pgid == pgid:
            group_members.append(pid)
    stack = [pgid]
    seen = {pgid}
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in seen:
                seen.add(child)
                descendants.append(child)
                stack.append(child)
    for pid in descendants + group_members:
        _kill_pid(pid)


class JobHandle:
    def __init__(self):
        self._cancel = threading.Event()
        self._proc = None
        self._lock = threading.Lock()

    def cancel(self):
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_group(proc)

    @property
    def cancelled(self):
        return self._cancel.is_set()


def _limit_resources(timeout, memory_bytes, fsize_bytes):
    cpu = max(1, int(timeout) + 1)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
    if memory_bytes:
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
    os.umask(0o077)


def run_job(
    workspace,
    profile,
    extra_args=None,
    *,
    timeout=DEFAULT_TIMEOUT,
    memory_mib=None,
    allow_unsandboxed_local=False,
    handle=None,
    save_receipt=True,
):
    _require_non_root()
    if not isinstance(timeout, int) or timeout < 1 or timeout > MAX_TIMEOUT:
        raise JobError("Timeout must be an integer from 1 to " + str(MAX_TIMEOUT) + " seconds")
    memory_bytes = None
    if memory_mib is not None:
        if not isinstance(memory_mib, int) or memory_mib < 32 or memory_mib > 65536:
            raise JobError("Memory cap must be an integer MiB value from 32 to 65536")
        memory_bytes = memory_mib * 1024 * 1024
    record = validate_workspace(workspace)
    checkout = record["checkout"]
    command = build_argv(profile, extra_args, checkout)
    probe = probe_sandbox()
    env = _clean_env(record["home"], checkout)
    wrapped, sandbox_name, network_isolated = _wrap_command(
        command, record["workspace"], checkout, env, probe, allow_unsandboxed_local
    )
    if sandbox_name == "bwrap":
        # Retry merged-/usr layout if the first bwrap form cannot exec.
        probe_ok, _ = _run_probe(wrapped[: wrapped.index("--")] + ["--", _which_abs(TRUE_CANDIDATES)])
        if not probe_ok:
            wrapped = _bwrap_merged_usr_argv(
                probe["bwrap"]["path"], record["workspace"], checkout, command, env
            )

    handle = handle or JobHandle()
    stdout_sink = {"data": b"", "truncated": False}
    stderr_sink = {"data": b"", "truncated": False}
    timed_out = False
    cancelled = False

    def preexec():
        _limit_resources(timeout, memory_bytes, DEFAULT_FSIZE_BYTES)

    try:
        proc = subprocess.Popen(
            wrapped,
            cwd=str(checkout),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=preexec,
        )
    except OSError as exc:
        raise JobError("Failed to start the allowlisted job") from exc

    with handle._lock:
        handle._proc = proc
    if handle.cancelled:
        _kill_group(proc)

    out_thread = threading.Thread(target=_read_capped, args=(proc.stdout, MAX_OUTPUT_BYTES, stdout_sink), daemon=True)
    err_thread = threading.Thread(target=_read_capped, args=(proc.stderr, MAX_OUTPUT_BYTES, stderr_sink), daemon=True)
    out_thread.start()
    err_thread.start()

    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        if handle.cancelled:
            cancelled = True
            _kill_group(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_group(proc)
            break
        time.sleep(0.05)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.wait(timeout=5)
    out_thread.join(timeout=5)
    err_thread.join(timeout=5)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()

    stdout = sanitize_output(stdout_sink["data"])
    stderr = sanitize_output(stderr_sink["data"])
    truncated = bool(stdout_sink["truncated"] or stderr_sink["truncated"])
    receipt = {
        "schema": 1,
        "profile": profile,
        "argv": command,
        "workspace": str(record["workspace"]),
        "checkout": str(checkout),
        "task": record["task"],
        "base_commit": record["base_commit"],
        "timeout_seconds": timeout,
        "memory_mib": memory_mib,
        "sandbox": sandbox_name,
        "network_isolated": network_isolated,
        "allow_unsandboxed_local": bool(allow_unsandboxed_local),
        "exit_code": proc.returncode,
        "timed_out": timed_out,
        "cancelled": cancelled or handle.cancelled,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": bool(stdout_sink["truncated"]),
        "stderr_truncated": bool(stderr_sink["truncated"]),
        "truncated": truncated,
        "sandbox_probe": {
            "preferred": probe["preferred"],
            "network_isolation_available": probe["network_isolation_available"],
            "bwrap": probe["bwrap"]["reason"],
            "unshare_Urn": probe["unshare_Urn"]["reason"],
            "unshare_rn": probe["unshare_rn"]["reason"],
        },
    }
    if save_receipt:
        jobs = record["workspace"] / JOBS_DIR_NAME
        if jobs.exists():
            _lstat_owned(jobs, directory=True, private=True)
        else:
            jobs.mkdir(mode=0o700)
        name = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + profile + ".json"
        path = jobs / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(receipt, stream, indent=2, sort_keys=True)
            stream.write("\n")
        receipt["receipt"] = str(path)
    return receipt


def _install_cancel_signals(handle):
    def _handler(_signum, _frame):
        handle.cancel()

    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGTERM, _handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-sandbox", action="store_true", help="Report sandbox availability and exit")
    parser.add_argument("--list-profiles", action="store_true", help="List allowlisted job profiles and exit")
    parser.add_argument("--workspace", type=Path, help="Prepared owner workspace directory")
    parser.add_argument("--profile", help="Named allowlisted job profile")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Wall-clock timeout in seconds")
    parser.add_argument("--memory-mib", type=int, help="Optional address-space cap in MiB")
    parser.add_argument("--json", action="store_true", help="Print the job receipt as JSON")
    parser.add_argument(
        "--allow-unsandboxed-local",
        action="store_true",
        help="Owner-only local testing without network isolation; recorded as network_isolated false",
    )
    parser.add_argument("extra", nargs=argparse.REMAINDER, help="Profile extra arguments after --")
    args = parser.parse_args(argv)
    extra = list(args.extra)
    if extra and extra[0] == "--":
        extra = extra[1:]

    try:
        if args.probe_sandbox:
            print(json.dumps(probe_sandbox(), indent=2, sort_keys=True))
            return 0
        if args.list_profiles:
            print(json.dumps(list_profiles(), indent=2, sort_keys=True))
            return 0
        if os.geteuid() == 0:
            parser.error("Run as an unprivileged owner, not root")
        if args.workspace is None or args.profile is None:
            parser.error("job execution requires --workspace and --profile")
        handle = JobHandle()
        _install_cancel_signals(handle)
        receipt = run_job(
            args.workspace,
            args.profile,
            extra,
            timeout=args.timeout,
            memory_mib=args.memory_mib,
            allow_unsandboxed_local=args.allow_unsandboxed_local,
            handle=handle,
        )
    except JobError as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        print("profile: " + receipt["profile"])
        print("sandbox: " + receipt["sandbox"])
        print("network_isolated: " + str(receipt["network_isolated"]).lower())
        print("exit_code: " + str(receipt["exit_code"]))
        if receipt["timed_out"]:
            print("timed_out: true")
        if receipt["cancelled"]:
            print("cancelled: true")
        if receipt["truncated"]:
            print("truncated: true")
        if receipt["stdout"]:
            sys.stdout.write(receipt["stdout"])
            if not receipt["stdout"].endswith("\n"):
                sys.stdout.write("\n")
        if receipt["stderr"]:
            sys.stderr.write(receipt["stderr"])
            if not receipt["stderr"].endswith("\n"):
                sys.stderr.write("\n")
        if receipt.get("receipt"):
            print("receipt: " + receipt["receipt"])
    if receipt["cancelled"] or receipt["timed_out"]:
        return 3
    return 0 if receipt["exit_code"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
