"""Read-only inventory for a future permanent installer. Never mounts or modifies disks."""
import argparse
import json
import os
import platform
import subprocess

def inventory(run=subprocess.run):
    proc = run(["lsblk", "--json", "--bytes", "--output", "NAME,PATH,TYPE,SIZE,RO,RM,TRAN,FSTYPE,MOUNTPOINTS,MODEL,SERIAL"],
               capture_output=True, text=True, check=True, timeout=15)
    data = json.loads(proc.stdout)
    if not isinstance(data.get("blockdevices"), list):
        raise ValueError("invalid lsblk inventory")
    return data["blockdevices"]

def inspect_tree(disk):
    nodes = [disk]
    for child in disk.get("children") or []:
        nodes.extend(inspect_tree(child))
    return nodes

def describe(disks):
    result = []
    for d in disks:
        if d.get("type") != "disk":
            continue
        nodes = inspect_tree(d)
        mounted = sorted({str(m) for n in nodes for m in (n.get("mountpoints") or []) if m})
        result.append({"path": d.get("path"), "size_bytes": d.get("size"), "model": d.get("model"),
                       "serial": d.get("serial"), "transport": d.get("tran"),
                       "read_only": d.get("ro"), "removable": d.get("rm"),
                       "mountpoints": mounted, "filesystems": sorted({n["fstype"] for n in nodes if n.get("fstype")}),
                       "status": "in_use" if mounted else "not_validated_for_install",
                       "install_allowed": False})
    return result

def main():
    ap = argparse.ArgumentParser(description="Read-only VictorLinux permanent-install inventory; no installation")
    ap.parse_args()
    try:
        print(json.dumps({"architecture": platform.machine(),
                          "firmware": "UEFI" if os.path.isdir("/sys/firmware/efi") else "legacy_or_unknown",
                          "disks": describe(inventory()), "installer_available": False,
                          "note": "Unmounted is not empty or safe to erase. No target is approved by this inventory."}, indent=2))
        return 0
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(json.dumps({"error": str(exc), "installer_available": False}))
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
