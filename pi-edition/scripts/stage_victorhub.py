"""Stage the reviewed, local-only VictorHub subset. No upstream installer is run."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

LOCK = Path(__file__).resolve().with_name("victorhub.lock.json")
UPSTREAM = "https://github.com/Victorious93/pyra-claw.git"
FILES = (
    "LICENSE", "docs/VICTORHUB.md",
    "hub/src/pyra_hub/__init__.py", "hub/src/pyra_hub/wol.py",
    "tools/local_wake.py", "tools/victorhub.py", "tools/victorserver.py",
    "tools/victor_fleet_status.py", "tools/victorserver_web.py", "tools/victorserver.html",
)

# Resolve relative to the installed executable so the staged tree can be tested unprivileged.
LAUNCHER = b"""#!/usr/bin/python3 -I
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib/victorhub/tools"))
from victorhub import main
sys.exit(main())
"""


def read_pin():
    pin = json.loads(LOCK.read_text())
    if not re.fullmatch(r"[0-9a-f]{40}", pin["commit"]) or set(pin["sha256"]) != set(FILES):
        raise ValueError("unexpected VictorHub pin or file list")
    return pin


def fetch(repo, commit):
    # Fetch objects only. Do not check out files or execute scripts from the other project.
    subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", "--no-tags", "--depth=1",
                    UPSTREAM, commit], check=True, timeout=120)


def stage(tree, source=None):
    pin = read_pin()
    verified = {}
    with tempfile.TemporaryDirectory() as tmp:
        if source is None:
            source = Path(tmp) / "objects.git"
            fetch(source, pin["commit"])
        for name in FILES:
            data = subprocess.check_output(
                ["git", "-C", str(source), "cat-file", "blob", pin["commit"] + ":" + name],
                timeout=30)
            if hashlib.sha256(data).hexdigest() != pin["sha256"][name]:
                raise ValueError(f"VictorHub checksum mismatch for {name}")
            verified[name] = data
    root = tree / "usr/local/lib/victorhub"
    if root.exists() or (tree / "usr/local/bin/victorhub").exists():
        raise FileExistsError("use a clean image staging directory")
    for name, data in verified.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o644)
    binary = tree / "usr/local/bin/victorhub"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(LAUNCHER)
    binary.chmod(0o755)
    record = tree / "usr/share/victorlinux/victorhub.lock.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(LOCK.read_bytes())
    print("Staged VictorHub", pin["commit"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    parser.add_argument("--source", type=Path, help="optional existing local Git source")
    args = parser.parse_args()
    stage(args.tree, args.source)
