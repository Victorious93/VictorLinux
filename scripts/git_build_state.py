#!/usr/bin/env python3
"""Capture git identity for the Arch ISO build manifest.

The Arch build writes rendered templates and fleet copies into the working tree
before the ISO is produced. `git status` after those writes reports a dirty tree
even on a clean CI checkout, so this helper must run on the source checkout
before the build mutates it.

Ignored build inputs such as `airootfs/root/sources/` and `out/` do not count as
dirty. A modified tracked file or an untracked, non-ignored file does.
"""
import json
import subprocess
import sys


def git_output(args, cwd=None):
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return proc.stdout.strip()


def git_build_state(cwd=None):
    porcelain = git_output(["status", "--porcelain"], cwd=cwd)
    return {
        "commit": git_output(["rev-parse", "HEAD"], cwd=cwd),
        "dirty": bool(porcelain),
        "branch": git_output(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd),
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cwd = argv[0] if argv else None
    json.dump(git_build_state(cwd=cwd), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

