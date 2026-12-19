"""Owner-local preparation and checkpoints for independent Git development workspaces.

No scheduler, remote executor, provider credentials, network fetch, or agent launch.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

TASK_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
GIT = "/usr/bin/git"
MAX_PATCH_BYTES = 8 * 1024 * 1024


class WorkspaceError(RuntimeError):
    pass


def _git(args, home, *, capture=False, output=None, allow_file=False):
    # Do not inherit GIT_* variables, credential helpers, global config, hooks,
    # user PATH entries, or proxy configuration.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home),
           "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_PROTOCOL_FROM_USER": "0"}
    cmd = [GIT, "--no-replace-objects", "-c", "core.hooksPath=/dev/null",
           "-c", "protocol.allow=never", "-c", "protocol.file.allow=" +
           ("always" if allow_file else "never"), "-c", "submodule.recurse=false", *args]
    try:
        with subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE if capture else (output if output is not None else subprocess.DEVNULL),
                              stderr=subprocess.DEVNULL, start_new_session=True) as proc:
            try:
                out, _ = proc.communicate(timeout=120)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.communicate()
                raise
            if proc.returncode:
                raise WorkspaceError("Git workspace preparation failed; inspect the trusted source locally")
            return out.decode("ascii").strip() if capture else None
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        raise WorkspaceError("Git unavailable, invalid output, or preparation timed out") from None


def _private_root(root):
    root = Path(root).absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise WorkspaceError("Workspace root must be owner-owned, mode 0700, not a symlink")
    return root.resolve(strict=True)


def prepare(root, source, commit, task):
    """Create one fresh checkout at an exact commit, without touching source refs.

    Source is selected by the local owner, not by a remote agent. The source
    repository and its parent directories must be trusted and stable. Separate
    clones avoid sharing writable Git metadata with other agent workspaces.
    """
    if not isinstance(task, str) or not TASK_ID.fullmatch(task):
        raise WorkspaceError("Task must be 1–48 lowercase letters, digits or hyphens")
    if not isinstance(commit, str) or not COMMIT_ID.fullmatch(commit):
        raise WorkspaceError("Specify an exact lowercase full commit hash, not a branch or tag")
    source = Path(source).expanduser().resolve(strict=True)
    if not source.is_dir() or source == Path("/") or source == Path.home().resolve():
        raise WorkspaceError("Choose a trusted dedicated local Git repository")
    root_path = Path(root).expanduser()
    resolved = root_path.resolve()
    if resolved == source or resolved in source.parents or source in resolved.parents:
        raise WorkspaceError("Source repository and workspace root must be separate")
    root = _private_root(root_path)
    # Unique directory per attempt, never overwrite or reuse a previous checkout.
    job = Path(tempfile.mkdtemp(prefix=task + "-", dir=root))
    checkout, home, template = job / "checkout", job / "home", job / "empty-template"
    branch = "victor-task/" + task
    try:
        home.mkdir(mode=0o700)
        template.mkdir(mode=0o700)
        _git(["clone", "--no-local", "--no-checkout", "--no-tags",
              "--no-recurse-submodules", "--template=" + str(template), "--",
              str(source), str(checkout)], home, allow_file=True)
        actual = _git(["-C", str(checkout), "rev-parse", "--verify", commit + "^{commit}"],
                      home, capture=True)
        if actual != commit:
            raise WorkspaceError("Requested hash does not identify the exact available commit")
        _git(["-C", str(checkout), "checkout", "--no-recurse-submodules",
              "-b", branch, commit], home)
        _git(["-C", str(checkout), "remote", "remove", "origin"], home)
        for key, value in (("core.hooksPath", "/dev/null"), ("protocol.allow", "never"),
                           ("protocol.file.allow", "never"), ("submodule.recurse", "false")):
            _git(["-C", str(checkout), "config", "--local", key, value], home)
        record = {"schema": 1, "task": task, "base_commit": commit,
                  "branch": branch, "checkout": str(checkout),
                  "status": "prepared", "agent_started": False}
        # Metadata outside the checkout; no claim of tamper resistance against
        # code running as the same user.
        fd = os.open(job / "workspace.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.write("\n")
        return record
    except BaseException:
        # Only remove the new, private attempt directory created above.
        shutil.rmtree(job)
        raise


def checkpoint(workspace):
    """Save tracked changes relative to the workspace's original pinned commit."""
    workspace = Path(workspace).expanduser().absolute()
    for directory in (workspace, workspace / "home", workspace / "checkout", workspace / "checkout" / ".git"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise WorkspaceError("Use a stable, owner-controlled workspace from this tool")
    if stat.S_IMODE(workspace.stat().st_mode) != 0o700:
        raise WorkspaceError("Workspace must be private (0700)")
    metadata_path = workspace / "workspace.json"
    metadata_info = metadata_path.lstat()
    if (not stat.S_ISREG(metadata_info.st_mode) or metadata_info.st_uid != os.getuid()
            or metadata_info.st_size > 8192 or metadata_info.st_mode & 0o077):
        raise WorkspaceError("Invalid workspace metadata")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    checkout, home = workspace / "checkout", workspace / "home"
    base = metadata.get("base_commit") if isinstance(metadata, dict) else None
    if (not isinstance(base, str) or not COMMIT_ID.fullmatch(base) or metadata.get("schema") != 1
            or metadata.get("checkout") != str(checkout)):
        raise WorkspaceError("Checkpoint requires this tool's original pinned checkout")
    git_dir = ["-C", str(checkout), "--git-dir=" + str(checkout / ".git"), "--work-tree=" + str(checkout)]
    if _git([*git_dir, "rev-parse", "--verify", base + "^{commit}"], home, capture=True) != base:
        raise WorkspaceError("Original pinned commit is unavailable")
    # TemporaryFile keeps the output out of memory until its size has been checked.
    # Return the result only after the patch and manifest have both been written.
    with tempfile.TemporaryFile(dir=workspace) as diff:
        _git([*git_dir, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames",
              "--ignore-submodules=all", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", base, "--"],
             home, output=diff)
        size = diff.tell()
        if size == 0:
            return {"status": "no_tracked_changes", "base_commit": base}
        if size > MAX_PATCH_BYTES:
            raise WorkspaceError("Checkpoint exceeds the 8 MiB patch size limit")
        diff.seek(0)
        path = Path(tempfile.mkdtemp(prefix="checkpoint-", dir=workspace))
        try:
            manifest = {"schema": 1, "status": "saved", "base_commit": base, "bytes": size,
                        "patch": str(path / "changes.patch")}
            with (path / "changes.patch").open("xb") as target:
                shutil.copyfileobj(diff, target)
            (path / "checkpoint.json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
        except BaseException:
            shutil.rmtree(path)
            raise
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, help="Save a private patch from a prepared workspace directory")
    parser.add_argument("--root", type=Path, help="Private workspace directory")
    parser.add_argument("--repo", type=Path, help="Owner-selected trusted local repo")
    parser.add_argument("--commit", help="Full immutable commit hash")
    parser.add_argument("--task", help="Local task identifier")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("Run as an unprivileged owner, not root")
    prepare_args = (args.root, args.repo, args.commit, args.task)
    if args.checkpoint is not None and any(value is not None for value in prepare_args):
        parser.error("--checkpoint cannot be used with checkout preparation options")
    if args.checkpoint is None and any(value is None for value in prepare_args):
        parser.error("preparation requires --root, --repo, --commit and --task")
    os.umask(0o077)
    try:
        result = checkpoint(args.checkpoint) if args.checkpoint is not None else prepare(*prepare_args)
    except (WorkspaceError, OSError, ValueError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
