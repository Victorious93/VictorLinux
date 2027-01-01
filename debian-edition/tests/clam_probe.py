"""Run inside the booted image by vm_test.py smoke: victorclam against the image's own clamscan.

The image has no virus definitions (they download only when the owner asks), so this gives clamscan a one-line
signature of its own for a harmless marker file. It checks what host tests with a fake ClamAV cannot: that this
ClamAV build accepts the arguments and that its output is read correctly (flagged, too large, unreadable, a name that
is not UTF-8). Usage: clam_probe.py [LIBDIR]; run it as an ordinary user, or the unreadable file stays readable.
"""
import hashlib
import json
import os
import sys
import tempfile

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "/usr/local/lib/victorlinux")
import victorclam as vc  # noqa: E402

MARKER = b"victorlinux virus scan probe, harmless\n"

d = tempfile.mkdtemp(prefix="clamprobe-")
db, files = os.path.join(d, "db"), os.path.join(d, "files")
os.mkdir(db)
os.mkdir(files)
with open(os.path.join(db, "probe.hdb"), "w") as f:
    f.write(f"{hashlib.md5(MARKER).hexdigest()}:{len(MARKER)}:VictorLinux.Probe\n")
for name in (b"flagged.txt", b"caf\xe9.txt"):
    with open(os.path.join(os.fsencode(files), name), "wb") as f:
        f.write(MARKER)
with open(os.path.join(files, "ok.txt"), "w") as f:
    f.write("nothing here\n")
with open(os.path.join(files, "big.bin"), "wb") as f:
    f.truncate(150 * 1000 * 1000)                                   # sparse: over ClamAV's file size limit
with open(os.path.join(files, "locked.txt"), "w") as f:
    f.write("x")
os.chmod(os.path.join(files, "locked.txt"), 0)

argv = vc.scan_argv(files)
p = vc._run(argv[:1] + ["-d", db] + argv[1:], timeout=600)
print(p.stdout + p.stderr)
result = vc.parse_scan(p.stdout, p.returncode)
print(json.dumps(result))
want = {"clean": False, "infected": 2, "skipped_count": 1, "unreadable": 1}
got = {k: result[k] for k in want}
print("CLAMPROBE-" + ("OK" if got == want else f"BAD exit={p.returncode} got={got}"))
