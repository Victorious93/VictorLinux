#!/usr/bin/env bash
# Shared paths and helpers for the Victorious partner setup kit.
# No secrets live here. Attribute work to Victorious.

PARTNER_ROOT="${VICTORIOUS_PARTNER_HOME:-$HOME/.local/share/victorious-partner}"
STATE_DIR="$PARTNER_ROOT/state"
LOG_DIR="$PARTNER_ROOT/logs"
REPORT_DIR="$PARTNER_ROOT/reports"
REPO_DIR="$PARTNER_ROOT/repos"
MODEL_DIR="$PARTNER_ROOT/models"
SRC_DIR="$PARTNER_ROOT/src"
VENV_DIR="$PARTNER_ROOT/venv"
BIN_DIR="$PARTNER_ROOT/bin"
KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODEL_PORT="${VICTORIOUS_MODEL_PORT:-8080}"
MODEL_HOST="127.0.0.1"

# Default base model: official Qwen3 0.6B Q8_0, Apache-2.0.
# Phone plan prefers 0.6B until a phone test picks otherwise.
DEFAULT_MODEL_ID="0.6b"

mkdirs() {
  mkdir -p "$STATE_DIR" "$LOG_DIR" "$REPORT_DIR" "$REPO_DIR" "$MODEL_DIR" "$SRC_DIR" "$BIN_DIR"
}

stamp() { date '+%Y-%m-%d %H:%M:%S %Z'; }

say() { printf '%s\n' "$*"; }

step() {
  local n="$1" total="$2"
  shift 2
  printf '\n======== Step %s of %s: %s ========\n' "$n" "$total" "$*"
}

ok() { printf 'OK: %s\n' "$*"; }
note() { printf 'NOTE: %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*"; }

write_state() {
  local key="$1" value="$2"
  mkdir -p "$STATE_DIR"
  printf '%s\n' "$value" > "$STATE_DIR/$key"
}

read_state() {
  local key="$1"
  if [[ -f "$STATE_DIR/$key" ]]; then
    cat "$STATE_DIR/$key"
  else
    printf ''
  fi
}

model_choice() {
  local choice="${VICTORIOUS_BASE_MODEL:-$DEFAULT_MODEL_ID}"
  choice="$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')"
  case "$choice" in
    0.6b|0.6|qwen3-0.6b) printf '0.6b' ;;
    1.7b|1.7|qwen3-1.7b) printf '1.7b' ;;
    *) printf '0.6b' ;;
  esac
}

model_file_for() {
  case "$1" in
    1.7b) printf 'Qwen3-1.7B-Q8_0.gguf' ;;
    *) printf 'Qwen3-0.6B-Q8_0.gguf' ;;
  esac
}

model_url_for() {
  case "$1" in
    1.7b) printf 'https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q8_0.gguf' ;;
    *) printf 'https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q8_0.gguf' ;;
  esac
}

model_sha_for() {
  case "$1" in
    1.7b) printf '061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a' ;;
    *) printf '9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031' ;;
  esac
}
