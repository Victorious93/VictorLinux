#!/usr/bin/env bash
# Victorious partner self-check. Prints PASS or FAIL for each item.
# Exit 0 if every required check passes.
# A failed ROCm/gfx1030 check is a WARNING, not a FAIL, when Vulkan and the model answer both pass.
# Warnings do not fail the run. Other failed checks still fail the run, including when the model cannot answer.
set -uo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$KIT_DIR/lib.sh"
mkdirs

RESULT_FILE="$STATE_DIR/last-verify.tsv"
: > "$RESULT_FILE"
FAILS=0
PASSES=0
WARNINGS=0
VULKAN_OK=0
MODEL_ANSWER_OK=0
ROCM_OK=0
ROCM_MSG=""
STARTED_SERVER=0

record() {
  local status="$1" id="$2" msg="$3"
  printf '%s\t%s\t%s\n' "$status" "$id" "$msg" >> "$RESULT_FILE"
  printf '%s: %s — %s\n' "$status" "$id" "$msg"
  if [[ "$status" == "PASS" ]]; then
    PASSES=$((PASSES + 1))
  elif [[ "$status" == "WARNING" ]]; then
    WARNINGS=$((WARNINGS + 1))
  else
    FAILS=$((FAILS + 1))
  fi
}

pass() { record PASS "$1" "$2"; }
fail() { record FAIL "$1" "$2"; }
warn_check() { record WARNING "$1" "$2"; }

check_os() {
  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
    if [[ "${ID:-}" == "ubuntu" && "${VERSION_ID:-}" == "24.04" ]]; then
      pass "ubuntu" "Ubuntu 24.04"
      return
    fi
    fail "ubuntu" "Expected Ubuntu 24.04, found ${PRETTY_NAME:-unknown}"
    return
  fi
  fail "ubuntu" "Could not read the system name"
}

check_gpu() {
  local gpu
  gpu="$(lspci -nn 2>/dev/null | grep -iE 'VGA|Display|3D' || true)"
  if printf '%s' "$gpu" | grep -qiE '6800 XT|73bf'; then
    pass "gpu" "Radeon RX 6800 XT detected"
  else
    fail "gpu" "RX 6800 XT not detected"
  fi
}

check_driver() {
  if lsmod 2>/dev/null | awk '{print $1}' | grep -qx amdgpu; then
    pass "amdgpu" "AMD graphics driver is loaded"
  elif [[ -d /sys/module/amdgpu ]]; then
    pass "amdgpu" "AMD graphics driver is loaded"
  else
    fail "amdgpu" "AMD graphics driver is not loaded"
  fi
}

check_vulkan() {
  if ! command -v vulkaninfo >/dev/null 2>&1; then
    fail "vulkan" "vulkaninfo is not installed"
    return
  fi
  local out
  out="$(vulkaninfo --summary 2>/dev/null || true)"
  if printf '%s' "$out" | grep -qiE '6800|AMD|RADV'; then
    VULKAN_OK=1
    pass "vulkan" "Vulkan sees an AMD graphics device"
  else
    fail "vulkan" "Vulkan did not report an AMD graphics device"
  fi
}

check_rocm() {
  # Record the ROCm result, but do not print it yet.
  # The line is written after the model-answer check, because a failed
  # ROCm/gfx1030 check is only a WARNING when Vulkan and the model answer both pass.
  # Vulkan is the main RX 6800 XT path. ROCm is experimental.
  local rocminfo_bin=""
  if command -v rocminfo >/dev/null 2>&1; then
    rocminfo_bin="$(command -v rocminfo)"
  elif [[ -x /opt/rocm/bin/rocminfo ]]; then
    rocminfo_bin="/opt/rocm/bin/rocminfo"
  fi
  if [[ -z "$rocminfo_bin" ]]; then
    ROCM_OK=0
    ROCM_MSG="rocminfo is not installed"
    return
  fi
  local out
  out="$(HSA_OVERRIDE_GFX_VERSION=10.3.0 "$rocminfo_bin" 2>/dev/null || true)"
  if printf '%s' "$out" | grep -qi 'gfx1030'; then
    ROCM_OK=1
    ROCM_MSG="ROCm sees gfx1030"
  else
    ROCM_OK=0
    ROCM_MSG="ROCm did not report gfx1030"
  fi
}

report_rocm() {
  if (( ROCM_OK )); then
    pass "rocm" "$ROCM_MSG"
    return
  fi
  if (( VULKAN_OK && MODEL_ANSWER_OK )); then
    warn_check "rocm" "$ROCM_MSG. Vulkan passed and the model answered, so this is a warning, not a failed setup"
    return
  fi
  fail "rocm" "$ROCM_MSG"
}

check_python() {
  if [[ -x "$VENV_DIR/bin/python" ]] && "$VENV_DIR/bin/python" -c 'import sys; print(sys.version)' >/dev/null 2>&1; then
    pass "python" "Python environment works"
  else
    fail "python" "Python environment is missing"
  fi
}

check_runtime() {
  if [[ -x "$BIN_DIR/llama-server" ]]; then
    pass "llama" "Model runtime llama-server is present"
  else
    fail "llama" "Model runtime llama-server is missing"
  fi
}

check_repos() {
  local list="$KIT_DIR/repos.txt"
  local missing=0
  local name url
  if [[ ! -f "$list" ]]; then
    fail "repos" "repos.txt is missing"
    return
  fi
  while read -r name url; do
    [[ -z "${name:-}" || "$name" == \#* ]] && continue
    if [[ ! -d "$REPO_DIR/$name/.git" ]]; then
      missing=$((missing + 1))
      fail "repo-$name" "$name is not downloaded"
    else
      pass "repo-$name" "$name is downloaded"
    fi
  done < "$list"
  if (( missing == 0 )); then
    pass "repos" "All listed repos are downloaded"
  fi
}

check_model_file() {
  local choice file sha dest have
  choice="$(model_choice)"
  file="$(model_file_for "$choice")"
  sha="$(model_sha_for "$choice")"
  dest="$MODEL_DIR/$file"
  if [[ ! -f "$dest" ]]; then
    fail "model-file" "Model file $file is missing"
    return
  fi
  have="$(sha256sum "$dest" | awk '{print $1}')"
  if [[ "$have" == "$sha" ]]; then
    pass "model-file" "Model file $file matches its checksum"
  else
    fail "model-file" "Model file $file does not match its checksum"
  fi
}

server_up() {
  curl -fsS --max-time 3 "http://$MODEL_HOST:$MODEL_PORT/health" >/dev/null 2>&1
}

start_server_if_needed() {
  if server_up; then
    return 0
  fi
  if [[ -x "$BIN_DIR/start-model.sh" ]]; then
    bash "$BIN_DIR/start-model.sh" >/dev/null 2>&1 || true
    STARTED_SERVER=1
  fi
  local i
  for i in $(seq 1 60); do
    if server_up; then
      return 0
    fi
    sleep 2
  done
  return 1
}

check_model_answer() {
  if [[ ! -x "$BIN_DIR/llama-server" ]]; then
    fail "model-answer" "Cannot test an answer because the model runtime is missing"
    return
  fi
  if ! start_server_if_needed; then
    fail "model-answer" "Model server did not start"
    return
  fi
  local body resp
  body='{"messages":[{"role":"user","content":"Reply with the single word READY."}],"max_tokens":32,"temperature":0}'
  resp="$(curl -fsS --max-time 120 "http://$MODEL_HOST:$MODEL_PORT/v1/chat/completions" \
    -H 'Content-Type: application/json' -d "$body" 2>/dev/null || true)"
  if printf '%s' "$resp" | grep -q '"content"'; then
    local text
    text="$(printf '%s' "$resp" | python3 -c 'import json,sys
try:
  data=json.load(sys.stdin)
  print(data["choices"][0]["message"]["content"].strip())
except Exception:
  print("")' 2>/dev/null || true)"
    if [[ -n "$text" ]]; then
      MODEL_ANSWER_OK=1
      pass "model-answer" "Model answered a test prompt"
    else
      fail "model-answer" "Model replied, but the answer was empty"
    fi
  else
    fail "model-answer" "Model did not answer the test prompt"
  fi
}

check_phone() {
  if ! command -v adb >/dev/null 2>&1; then
    fail "phone" "adb is not installed"
    return
  fi
  adb start-server >/dev/null 2>&1 || true
  local devices unauthorized
  devices="$(adb devices | awk 'NR>1 && $2=="device" {print $1}')"
  unauthorized="$(adb devices | awk 'NR>1 && $2=="unauthorized" {print $1}')"
  if [[ -n "$devices" ]]; then
    pass "phone" "Phone is connected over USB and allowed"
  elif [[ -n "$unauthorized" ]]; then
    fail "phone" "Phone is plugged in but has not tapped Allow"
  else
    fail "phone" "No phone is connected over USB"
  fi
}

check_model_link() {
  # v1 meaning: the local model service on this PC answers on 127.0.0.1.
  # This is not proof that a phone has completed VictorLinux Model Link pairing.
  if server_up; then
    pass "model-link-local" "Local model service is reachable on this PC only"
  else
    fail "model-link-local" "Local model service is not reachable"
  fi
  note "Phone Model Link pairing is not claimed. No phone app speaks Model Link yet."
}

say "Victorious partner check"
say "Time: $(stamp)"
say ""

check_os
check_gpu
check_driver
check_vulkan
check_rocm
check_python
check_runtime
check_repos
check_model_file
check_model_answer
report_rocm
check_phone
check_model_link

say ""
say "Passed: $PASSES"
say "Warnings: $WARNINGS"
say "Failed: $FAILS"
printf '%s\n' "$PASSES" > "$STATE_DIR/last-verify-passes.txt"
printf '%s\n' "$FAILS" > "$STATE_DIR/last-verify-fails.txt"
write_state last_verify_time "$(stamp)"

if (( FAILS > 0 )); then
  say "Result: FAIL"
  say "Open RUNBOOK.md and find the red check."
  exit 1
fi
say "Result: PASS"
exit 0
