"""VictorLinux virus scan with ClamAV: on-demand scans as the owner, definition updates only when the owner asks.

Nothing here runs at boot or on a timer. The ClamAV definition updater (freshclam) ships turned off (hook 0200
disables `clamav-freshclam.service`), so the PC only contacts ClamAV's update servers when the owner presses
"Update virus definitions" (`victor-security virus-update`). A scan only reads files: it never deletes, moves or
quarantines anything, and it runs as the owner, so it can read only what the owner can read.

This module is pure logic plus small file reads rooted at `root` (default "/"), so it is tested without ClamAV.
Commands go through `runner` (a callable taking an argv list and a timeout).
"""
import os
import re
import subprocess

DB_DIR = "var/lib/clamav"
# Main signatures, daily updates and bytecode. Either the packed (.cvd) or the unpacked (.cld) form counts.
DB_PARTS = ("main", "daily", "bytecode")
# Places that are not real files; scanning them is slow or hangs.
SKIP_DIRS = ("/proc", "/sys", "/dev", "/run")
SCAN_TIMEOUT = 6 * 3600
UPDATE_TIMEOUT = 30 * 60
MAX_FINDINGS = 500
MAX_SKIPPED_SHOWN = 20
# With --alert-exceeds-max, clamscan reports a file it did not check because of a size or depth limit under this name.
# It is not a finding. A big file packed inside an archive is passed over without any line at all, hence LIMIT_NOTE.
LIMIT_SIGNATURE = "Heuristics.Limits.Exceeded"
LIMIT_NOTE = "ClamAV does not check very large files, including large files packed inside archives."


class ClamError(Exception):
    pass


def _run(argv, timeout=120):
    # File names are bytes: one that is not UTF-8 must not throw away the whole scan report.
    return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout)


def definitions_present(root="/"):
    """Names of the definition parts that exist (e.g. ["main", "daily"])."""
    d = os.path.join(root, DB_DIR)
    found = []
    for part in DB_PARTS:
        for ext in (".cvd", ".cld"):
            p = os.path.join(d, part + ext)
            if os.path.isfile(p) and not os.path.islink(p) and os.path.getsize(p) > 0:
                found.append(part)
                break
    return found


VERSION_RE = re.compile(r"^ClamAV\s+(?P<engine>[0-9][\w.\-]*)(?:/(?P<db>\d+)/(?P<date>.+))?$")


def parse_version(text):
    """`clamscan --version` prints `ClamAV 1.4.3/27500/Tue Dec 30 09:22:01 2026`, or just `ClamAV 1.4.3` with no
    definitions. Returns {"engine", "db_version", "db_date"}; the last two are None without definitions."""
    m = VERSION_RE.match((text or "").strip().splitlines()[0].strip() if (text or "").strip() else "")
    if not m:
        return None
    return {"engine": m.group("engine"), "db_version": int(m.group("db")) if m.group("db") else None,
            "db_date": m.group("date").strip() if m.group("date") else None}


def status(root="/", runner=_run):
    """Plain-words status of the scanner for the Security tab."""
    try:
        r = runner(["clamscan", "--version"], timeout=60)
    except FileNotFoundError:
        return {"installed": False, "engine": None, "db_version": None, "db_date": None, "definitions": [],
                "detail": "ClamAV is not part of this build."}
    except (OSError, subprocess.SubprocessError) as e:
        return {"installed": False, "engine": None, "db_version": None, "db_date": None, "definitions": [],
                "detail": f"Could not run ClamAV: {e}"}
    v = parse_version(r.stdout) or {"engine": None, "db_version": None, "db_date": None}
    parts = definitions_present(root)
    if not parts:
        detail = ("No virus definitions yet. Press Update virus definitions first (downloads about 300 MB from "
                  "ClamAV's servers; on a temporary session they last until power-off).")
    elif "main" not in parts or "daily" not in parts:
        detail = "Virus definitions are incomplete. Press Update virus definitions."
    elif v["db_date"]:
        detail = f"Virus definitions from {v['db_date']} (version {v['db_version']})."
    else:
        detail = "Virus definitions are present."
    return {"installed": True, **v, "definitions": parts, "detail": detail}


def check_scan_path(path):
    """The path to scan must be absolute, exist and not be a symbolic link. Returns the cleaned path."""
    if not path or not isinstance(path, str) or "\x00" in path or "\n" in path:
        raise ClamError("Choose a folder or file to scan.")
    if not os.path.isabs(path):
        raise ClamError("Use a full path (starting with /).")
    clean = os.path.normpath(path)
    if os.path.islink(clean):
        raise ClamError(f"Refusing to scan {clean}: it is a symbolic link. Choose the folder it points to.")
    if not os.path.exists(clean):
        raise ClamError(f"{clean} does not exist.")
    for skip in SKIP_DIRS:
        if clean == skip or clean.startswith(skip + "/"):
            raise ClamError(f"{clean} holds no real files to scan.")
    return clean


def scan_argv(path):
    """clamscan reads only: no --remove, --move or --copy, ever. Only infected files are listed."""
    argv = ["clamscan", "--recursive", "--infected", "--stdout", "--alert-exceeds-max=yes"]
    for skip in SKIP_DIRS:
        argv.append("--exclude-dir=^" + re.escape(skip) + "(/|$)")
    argv += ["--", check_scan_path(path)]
    return argv


SUMMARY_KEYS = {"Scanned files": "scanned", "Infected files": "infected", "Total errors": "errors"}


def parse_scan(stdout, returncode):
    """clamscan exits 0 (clean), 1 (something found) or 2 (an error, which can come with findings)."""
    findings, skipped, flagged, counts, in_summary = [], [], 0, {}, False
    for line in (stdout or "").splitlines():
        if line.startswith("----------- SCAN SUMMARY"):
            in_summary = True
            continue
        if in_summary:
            key, _, value = line.partition(":")
            if key.strip() in SUMMARY_KEYS:
                try:
                    counts[SUMMARY_KEYS[key.strip()]] = int(value.strip())
                except ValueError:
                    pass
            continue
        if line.endswith(" FOUND"):
            path, sep, sig = line[: -len(" FOUND")].rpartition(": ")
            if sep and path:
                if sig.strip().startswith(LIMIT_SIGNATURE):
                    skipped.append(path)
                    continue
                flagged += 1
                if len(findings) < MAX_FINDINGS:
                    findings.append({"path": path, "signature": sig.strip()})
    if returncode not in (0, 1, 2):
        raise ClamError(f"The scan stopped unexpectedly (exit {returncode}).")
    if returncode == 2 and not counts:
        raise ClamError("The scan could not run. Check that virus definitions are present.")
    # ClamAV versions differ on whether a skipped file counts as infected or as an error, so with any skipped file the
    # flagged lines themselves are counted.
    infected = flagged if skipped else counts.get("infected", flagged)
    counted_as_infected = bool(skipped) and counts.get("infected", 0) >= flagged + len(skipped)
    unreadable = max(0, counts.get("errors", 0) - (0 if counted_as_infected else len(skipped)))
    if returncode == 2 and not skipped:
        unreadable = max(1, unreadable)
    return {"clean": not infected and not skipped and returncode == 0, "infected": infected, "findings": findings,
            "scanned": counts.get("scanned"), "errors": counts.get("errors", 0), "unreadable": unreadable,
            "skipped": skipped[:MAX_FINDINGS], "skipped_count": len(skipped), "truncated": infected > len(findings)}


def scan(path, runner=_run):
    if not status(runner=runner)["definitions"]:
        raise ClamError("No virus definitions yet. Press Update virus definitions first.")
    argv = scan_argv(path)
    try:
        r = runner(argv, timeout=SCAN_TIMEOUT)
    except FileNotFoundError:
        raise ClamError("ClamAV is not part of this build.")
    except subprocess.TimeoutExpired:
        raise ClamError("The scan took longer than 6 hours and was stopped. Scan a smaller folder.")
    result = parse_scan(r.stdout, r.returncode)
    result["path"] = argv[-1]
    return result


def update_definitions(runner=_run):
    """Root only (victor-security-priv). freshclam downloads from ClamAV's own servers and drops to the clamav user."""
    try:
        r = runner(["freshclam", "--stdout", "--no-warnings"], timeout=UPDATE_TIMEOUT)
    except FileNotFoundError:
        raise ClamError("ClamAV is not part of this build.")
    except subprocess.TimeoutExpired:
        raise ClamError("The update took longer than 30 minutes and was stopped. Try again later.")
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        if "up-to-date" in out or "up to date" in out:
            return "Virus definitions are already up to date."
        return "Virus definitions are updated."
    if r.returncode == 1:
        return "Virus definitions are already up to date."
    tail = out.strip().splitlines()[-1][-300:] if out.strip() else f"freshclam exit {r.returncode}"
    raise ClamError("Could not update virus definitions: " + tail)


def render_scan(result):
    n = result["scanned"]
    checked = f" ({n} files scanned)" if n is not None else ""
    skipped, unreadable = result.get("skipped", []), result.get("unreadable", 0)
    if result["infected"]:
        lines = [f"{result['infected']} file(s) flagged in {result['path']}. Nothing was deleted or moved:"]
        lines += [f"  {f['path']}: {f['signature']}" for f in result["findings"]]
        if result["truncated"]:
            lines.append(f"  (first {len(result['findings'])} shown)")
    elif skipped or unreadable:
        lines = [f"No viruses found in {result['path']} in the files that could be checked{checked}. "
                 "This is not a full result:"]
    else:
        return f"No viruses found in {result['path']}{checked}. {LIMIT_NOTE}"
    if skipped:
        total = result.get("skipped_count", len(skipped))
        lines.append(f"{total} file(s) too large to check:")
        lines += [f"  {path}" for path in skipped[:MAX_SKIPPED_SHOWN]]
        if total > MAX_SKIPPED_SHOWN:
            lines.append(f"  (first {MAX_SKIPPED_SHOWN} shown)")
    if unreadable:
        lines.append(f"{unreadable} file(s) could not be read (no permission, or damaged).")
    lines.append(LIMIT_NOTE)
    return "\n".join(lines)
