#!/usr/bin/env bash
# Write a short report the partner can send to the owner.
# Runs the checks first, then saves a text file and a JSON file.
set -uo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$KIT_DIR/lib.sh"
mkdirs

bash "$KIT_DIR/verify.sh"
verify_rc=$?

when="$(date '+%Y%m%d-%H%M%S')"
txt="$REPORT_DIR/partner-report-$when.txt"
json="$REPORT_DIR/partner-report-$when.json"

host="$(hostname 2>/dev/null || echo unknown)"
os="unknown"
if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  source /etc/os-release
  os="${PRETTY_NAME:-unknown}"
fi
gpu="$(lspci -nn 2>/dev/null | grep -iE 'VGA|Display|3D' | tr '\n' ';' || true)"
cpu="$(awk -F: '/model name/ {print $2; exit}' /proc/cpuinfo | sed 's/^ //')"
mem="$(awk '/MemTotal/ {printf "%.1f GB", $2/1024/1024}' /proc/meminfo)"
choice="$(model_choice)"
passes="$(cat "$STATE_DIR/last-verify-passes.txt" 2>/dev/null || echo 0)"
fails="$(cat "$STATE_DIR/last-verify-fails.txt" 2>/dev/null || echo 0)"

{
  echo "Victorious partner setup report"
  echo "Time: $(stamp)"
  echo "Computer name: $host"
  echo "System: $os"
  echo "Processor: $cpu"
  echo "Memory: $mem"
  echo "Graphics: $gpu"
  echo "Base model choice: Qwen3 $choice"
  echo "Checks passed: $passes"
  echo "Checks failed: $fails"
  if (( verify_rc == 0 )); then
    echo "Overall: PASS"
  else
    echo "Overall: FAIL"
  fi
  echo ""
  echo "Checks:"
  if [[ -f "$STATE_DIR/last-verify.tsv" ]]; then
    while IFS=$'\t' read -r status id msg; do
      echo "$status: $id — $msg"
    done < "$STATE_DIR/last-verify.tsv"
  fi
  echo ""
  echo "Notes:"
  echo "- This report does not include passwords, tokens, or phone serial numbers."
  echo "- Local model service reachable means the model answered on this PC."
  echo "- It does not mean a phone finished VictorLinux Model Link pairing."
  echo "- Nothing in this report was tested on the partner PC by the kit author."
} > "$txt"

python3 - "$json" "$txt" "$verify_rc" "$host" "$os" "$cpu" "$mem" "$gpu" "$choice" "$passes" "$fails" "$STATE_DIR/last-verify.tsv" <<'PY'
import json, sys, datetime
out, txt, rc, host, osname, cpu, mem, gpu, choice, passes, fails, tsv = sys.argv[1:]
checks = []
try:
    with open(tsv, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) == 3:
                checks.append({"status": parts[0], "id": parts[1], "message": parts[2]})
except FileNotFoundError:
    pass
doc = {
    "title": "Victorious partner setup report",
    "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "computer_name": host,
    "system": osname,
    "processor": cpu,
    "memory": mem,
    "graphics": gpu,
    "base_model": "Qwen3 " + choice,
    "passed": int(passes or 0),
    "failed": int(fails or 0),
    "overall": "PASS" if rc == "0" else "FAIL",
    "checks": checks,
    "notes": [
        "No passwords, tokens, or phone serial numbers are included.",
        "Local model service reachable is not phone Model Link pairing.",
    ],
}
with open(out, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, indent=2)
    fh.write("\n")
PY

echo ""
echo "Report saved:"
echo "  $txt"
echo "  $json"
echo "Send both files to the owner."
exit "$verify_rc"
