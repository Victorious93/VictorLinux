#!/usr/bin/env bash
# Victorious partner setup — one command, safe to run again.
# Installs the PC side for v1: GPU tools, ROCm, Python, llama.cpp, repos, base model, phone pairing prep.
# Never stores a GitHub token. Never reboots by itself.
set -euo pipefail

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$KIT_DIR/lib.sh"

TOTAL=8
LOG_FILE=""
FAILED=0
REBOOT_NEEDED=0

log_init() {
  mkdirs
  LOG_FILE="$LOG_DIR/install-$(date '+%Y%m%d-%H%M%S').log"
  exec > >(tee -a "$LOG_FILE") 2>&1
  say "Victorious partner setup"
  say "Started: $(stamp)"
  say "Log: $LOG_FILE"
  say "You can run this same command again. It skips work that is already done."
}

need_cmd() { command -v "$1" >/dev/null 2>&1; }

have_sudo() {
  if [[ "$(id -u)" -eq 0 ]]; then
    return 0
  fi
  if sudo -n true >/dev/null 2>&1; then
    return 0
  fi
  say "This setup needs your computer password once, to install software."
  say "Type the password and press Enter. The letters will not show. That is normal."
  sudo -v
}

as_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

mark_fail() {
  FAILED=1
  warn "$*"
  printf '%s\n' "$*" >> "$STATE_DIR/install-warnings.txt"
}

# ---------- Step 1 ----------
check_pc() {
  step 1 "$TOTAL" "checking this PC"
  : > "$STATE_DIR/install-warnings.txt"

  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
  else
    say "Could not read the system name. Stopping so nothing is changed."
    exit 1
  fi

  if [[ "${ID:-}" != "ubuntu" || "${VERSION_ID:-}" != "24.04" ]]; then
    say "This setup is for Ubuntu 24.04."
    say "This PC reports: ${PRETTY_NAME:-unknown}"
    say "Stopping so nothing is changed. Ask the guide bot what to do."
    exit 1
  fi
  ok "Ubuntu 24.04 found."

  local gpu
  gpu="$(lspci -nn 2>/dev/null | grep -iE 'VGA|Display|3D' || true)"
  printf '%s\n' "$gpu" > "$STATE_DIR/gpu-pci.txt"
  if printf '%s' "$gpu" | grep -qiE '6800 XT|73bf'; then
    ok "Radeon RX 6800 XT found."
    write_state gpu_match yes
  elif printf '%s' "$gpu" | grep -qi 'AMD\|ATI'; then
    warn "An AMD graphics card was found, but it does not look like the RX 6800 XT."
    warn "Setup will continue, but the graphics checks may fail."
    write_state gpu_match other-amd
  else
    warn "The RX 6800 XT was not found in the graphics list."
    warn "Setup will continue, but the graphics checks may fail."
    write_state gpu_match no
  fi

  local mem_kb
  mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
  local mem_gb=$(( mem_kb / 1024 / 1024 ))
  say "Memory seen: about ${mem_gb} GB."
  if (( mem_gb < 12 )); then
    warn "This PC has less memory than the expected 16 GB."
  fi

  local avail_kb
  avail_kb="$(df -Pk "$HOME" | awk 'NR==2 {print $4}')"
  local avail_gb=$(( avail_kb / 1024 / 1024 ))
  say "Free disk space: about ${avail_gb} GB."
  if (( avail_gb < 25 )); then
    say "Need about 25 GB free for drivers, tools, and the model. Stopping."
    exit 1
  fi
  ok "Disk space is enough."
}

# ---------- Step 2 ----------
install_basics() {
  step 2 "$TOTAL" "installing basic tools"
  have_sudo
  as_root apt-get update -y
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y \
    ca-certificates curl wget git python3 python3-venv python3-pip \
    build-essential cmake ninja-build pkg-config \
    pciutils usbutils mesa-vulkan-drivers vulkan-tools libvulkan-dev \
    adb openssl jq
  # Shader tools help the Vulkan build. If a package name differs, keep going
  # and let the build step report the problem.
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y \
    glslang-tools spirv-headers || note "Optional shader packages were not installed."
  ok "Basic tools are installed."
}

# ---------- Step 3 ----------
install_rocm() {
  step 3 "$TOTAL" "installing AMD GPU drivers and ROCm"
  have_sudo

  # Keep Ubuntu's own amdgpu kernel driver. Do not install a DKMS driver
  # that can replace it and leave a black screen.
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y \
    linux-firmware mesa-vulkan-drivers vulkan-tools || true

  if need_cmd rocminfo && rocminfo >/dev/null 2>&1; then
    ok "ROCm is already installed."
    write_state rocm_install present
  else
    local ver="6.3.4"
    local deb="amdgpu-install_6.3.60304-1_all.deb"
    local url="https://repo.radeon.com/amdgpu-install/${ver}/ubuntu/noble/${deb}"
    local tmp
    tmp="$(mktemp -d)"
    say "Downloading the AMD installer for ROCm ${ver}."
    say "This version is pinned because newer ROCm lists no longer name the RX 6800 XT."
    if ! wget -q -O "$tmp/$deb" "$url"; then
      mark_fail "Could not download the AMD ROCm installer."
      write_state rocm_install download-failed
      rm -rf "$tmp"
    else
      if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$tmp/$deb"; then
        mark_fail "Could not install the AMD ROCm installer package."
        write_state rocm_install installer-failed
      else
        say "Installing ROCm tools. The screen driver stays the Ubuntu one."
        if as_root amdgpu-install -y --usecase=rocm --no-dkms; then
          ok "ROCm install command finished."
          write_state rocm_install installed
        else
          mark_fail "ROCm install did not finish. The model can still try the Vulkan graphics path."
          write_state rocm_install failed
        fi
      fi
      rm -rf "$tmp"
    fi
  fi

  local user_name
  user_name="$(id -un)"
  as_root usermod -a -G render,video "$user_name" || true
  if id -nG "$user_name" | tr ' ' '\n' | grep -qx render && id -nG "$user_name" | tr ' ' '\n' | grep -qx video; then
    ok "This user can use the graphics groups."
  else
    REBOOT_NEEDED=1
    note "Graphics permission was added. It starts working after a restart."
  fi

  # gfx1030 often needs this override. Store it for later commands. Not a secret.
  cat > "$PARTNER_ROOT/rocm-env.sh" <<'EOF'
# Sourced before ROCm tools on the RX 6800 XT (gfx1030).
export HSA_OVERRIDE_GFX_VERSION=10.3.0
EOF
  ok "Saved the gfx1030 ROCm setting."
}

# ---------- Step 4 ----------
setup_python() {
  step 4 "$TOTAL" "setting up Python"
  if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    python3 -m venv "$VENV_DIR"
  fi
  "$VENV_DIR/bin/python" -m pip install --upgrade pip >/dev/null
  # Small helper libs only. No model weights here.
  "$VENV_DIR/bin/python" -m pip install --upgrade requests >/dev/null
  ok "Python environment is ready at $VENV_DIR"
  write_state python_venv ready
}

# ---------- Step 5 ----------
build_llama() {
  step 5 "$TOTAL" "installing the model runtime (llama.cpp)"
  local tag="b12375"
  local commit="9d25e0014c4b4b316873c01f4938c0e3c687287d"
  local src="$SRC_DIR/llama.cpp"

  if [[ ! -d "$src/.git" ]]; then
    git clone --filter=blob:none https://github.com/ggml-org/llama.cpp "$src"
  fi
  git -C "$src" fetch --tags --force origin
  git -C "$src" checkout --detach "$commit"
  ok "llama.cpp source is at $tag."

  local vulkan_bin="$src/build-vulkan/bin/llama-server"
  if [[ -x "$vulkan_bin" ]]; then
    ok "Vulkan model runtime is already built."
  else
    say "Building the Vulkan model runtime. This can take several minutes."
    cmake -S "$src" -B "$src/build-vulkan" -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=ON -DLLAMA_BUILD_SERVER=ON
    cmake --build "$src/build-vulkan" --config Release -j "$(nproc)"
    ok "Vulkan model runtime built."
  fi
  ln -sfn "$vulkan_bin" "$BIN_DIR/llama-server"
  if [[ -x "$src/build-vulkan/bin/llama-cli" ]]; then
    ln -sfn "$src/build-vulkan/bin/llama-cli" "$BIN_DIR/llama-cli"
  fi
  write_state llama_vulkan built

  local hipcc=""
  if need_cmd hipcc; then
    hipcc="$(command -v hipcc)"
  elif [[ -x /opt/rocm/bin/hipcc ]]; then
    hipcc="/opt/rocm/bin/hipcc"
  fi

  if [[ -n "$hipcc" ]]; then
    local hip_bin="$src/build-hip/bin/llama-server"
    if [[ -x "$hip_bin" ]]; then
      ok "ROCm model runtime is already built."
      write_state llama_hip built
    else
      say "Building the ROCm model runtime for gfx1030. This can take several minutes."
      if cmake -S "$src" -B "$src/build-hip" -G Ninja \
          -DCMAKE_BUILD_TYPE=Release -DGGML_HIP=ON -DAMDGPU_TARGETS=gfx1030 \
          -DLLAMA_BUILD_SERVER=ON \
        && cmake --build "$src/build-hip" --config Release -j "$(nproc)"; then
        ln -sfn "$hip_bin" "$BIN_DIR/llama-server-hip"
        ok "ROCm model runtime built."
        write_state llama_hip built
      else
        mark_fail "ROCm model runtime did not build. Vulkan runtime is still the one used to answer."
        write_state llama_hip failed
      fi
    fi
  else
    note "ROCm compiler was not found, so the ROCm model runtime was skipped."
    write_state llama_hip skipped
  fi
}

git_clone_one() {
  local name="$1" url="$2"
  local dest="$REPO_DIR/$name"
  if [[ -d "$dest/.git" ]]; then
    say "Already have $name. Updating if possible."
    if ! git -C "$dest" pull --ff-only; then
      note "$name could not be updated automatically. Leaving the existing copy."
    fi
    return 0
  fi

  if [[ -n "${PARTNER_GITHUB_TOKEN:-}" ]]; then
    local askpass
    askpass="$(mktemp)"
    cat > "$askpass" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  *Username*) printf '%s\n' "x-access-token" ;;
  *) printf '%s\n' "${PARTNER_GITHUB_TOKEN}" ;;
esac
EOF
    chmod 700 "$askpass"
    if ! GIT_ASKPASS="$askpass" GIT_TERMINAL_PROMPT=0 git clone "$url" "$dest"; then
      rm -f "$askpass"
      return 1
    fi
    rm -f "$askpass"
  else
    GIT_TERMINAL_PROMPT=0 git clone "$url" "$dest"
  fi
}

# ---------- Step 6 ----------
clone_repos() {
  step 6 "$TOTAL" "downloading the Victorious repos"
  local list="$KIT_DIR/repos.txt"
  if [[ ! -f "$list" ]]; then
    mark_fail "repos.txt is missing."
    return 0
  fi
  if [[ -z "${PARTNER_GITHUB_TOKEN:-}" ]]; then
    note "No GitHub token was given. Public repos do not need one."
    note "If a private repo is added later, set PARTNER_GITHUB_TOKEN to your own token and run again."
  else
    note "Using the GitHub token from PARTNER_GITHUB_TOKEN. It will not be saved."
  fi

  local name url
  while read -r name url; do
    [[ -z "${name:-}" || "$name" == \#* ]] && continue
    say "Repo: $name"
    if git_clone_one "$name" "$url"; then
      ok "$name is ready."
    else
      mark_fail "Could not download $name."
    fi
  done < "$list"
}

# ---------- Step 7 ----------
download_model() {
  step 7 "$TOTAL" "downloading the small base model"
  local choice file url sha dest
  choice="$(model_choice)"
  file="$(model_file_for "$choice")"
  url="$(model_url_for "$choice")"
  sha="$(model_sha_for "$choice")"
  dest="$MODEL_DIR/$file"
  write_state model_choice "$choice"
  say "Model: Qwen3 $choice ($file), Apache-2.0."

  if [[ -f "$dest" ]]; then
    local have
    have="$(sha256sum "$dest" | awk '{print $1}')"
    if [[ "$have" == "$sha" ]]; then
      ok "Model is already downloaded and matches its checksum."
      write_state model_status ready
      return 0
    fi
    warn "Existing model file does not match the checksum. Downloading it again."
    rm -f "$dest"
  fi

  local part="$dest.part"
  say "Downloading. This file is hundreds of megabytes. Please wait."
  if ! curl -L --fail --retry 3 -o "$part" "$url"; then
    mark_fail "Model download failed."
    write_state model_status download-failed
    rm -f "$part"
    return 0
  fi
  local got
  got="$(sha256sum "$part" | awk '{print $1}')"
  if [[ "$got" != "$sha" ]]; then
    mark_fail "Model checksum did not match. The file was not kept."
    write_state model_status checksum-failed
    rm -f "$part"
    return 0
  fi
  mv "$part" "$dest"
  ok "Model downloaded and checksum matched."
  write_state model_status ready
}

# ---------- Step 8 ----------
setup_pairing() {
  step 8 "$TOTAL" "setting up phone pairing"
  if ! need_cmd adb; then
    mark_fail "adb is not installed, so the phone cannot be checked yet."
    write_state phone_setup missing-adb
    return 0
  fi

  adb start-server >/dev/null 2>&1 || true
  local devices
  devices="$(adb devices | awk 'NR>1 && $2=="device" {print $1}')"
  local unauthorized
  unauthorized="$(adb devices | awk 'NR>1 && $2=="unauthorized" {print $1}')"

  if [[ -n "$devices" ]]; then
    local count
    count="$(printf '%s\n' "$devices" | grep -c . || true)"
    ok "Phone connected over USB and allowed. Count: $count"
    write_state phone_setup connected
    # Store only a short fingerprint, not a full serial, in the status file.
    printf '%s\n' "$devices" | sha256sum | awk '{print $1}' > "$STATE_DIR/phone-fingerprint.txt"
  elif [[ -n "$unauthorized" ]]; then
    note "A phone is plugged in, but it has not allowed this PC yet."
    note "Unlock the phone and tap Allow on the USB debugging question."
    write_state phone_setup unauthorized
  else
    note "No phone is connected yet."
    note "Plug the phone in with a USB cable, turn on USB debugging, and tap Allow."
    note "Then run: bash verify.sh"
    write_state phone_setup waiting
  fi

  cat > "$STATE_DIR/pairing-notes.txt" <<'EOF'
Phone pairing for v1 uses a USB cable and Android USB debugging.
Model Link on VictorLinux is a separate PC gateway pairing flow.
No phone app speaks Model Link yet, so this kit does not claim that link is paired.
The local model server stays on this PC only (127.0.0.1).
EOF
  ok "Pairing notes saved."
}

write_launchers() {
  cat > "$BIN_DIR/start-model.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
source "$KIT_DIR/lib.sh"
choice="\$(model_choice)"
file="\$(model_file_for "\$choice")"
model="\$MODEL_DIR/\$file"
server="\$BIN_DIR/llama-server"
if [[ ! -x "\$server" ]]; then
  echo "Model runtime is missing. Run install.sh again."
  exit 1
fi
if [[ ! -f "\$model" ]]; then
  echo "Model file is missing. Run install.sh again."
  exit 1
fi
if curl -fsS "http://\$MODEL_HOST:\$MODEL_PORT/health" >/dev/null 2>&1; then
  echo "Model server is already running."
  exit 0
fi
mkdir -p "\$LOG_DIR"
nohup "\$server" -m "\$model" --host "\$MODEL_HOST" --port "\$MODEL_PORT" -ngl 99 \
  > "\$LOG_DIR/llama-server.log" 2>&1 &
echo \$! > "\$STATE_DIR/llama-server.pid"
echo "Model server starting on \$MODEL_HOST:\$MODEL_PORT"
EOF
  chmod +x "$BIN_DIR/start-model.sh"
}

finish() {
  write_state install_finished "$(stamp)"
  if (( FAILED )); then
    write_state install_result partial
  else
    write_state install_result ok
  fi

  say ""
  say "======== Setup finished ========"
  if (( REBOOT_NEEDED )); then
    write_state reboot_needed yes
    say "Please restart the PC, then run this same install command one more time."
  else
    write_state reboot_needed no
  fi
  if (( FAILED )); then
    say "Some parts did not finish. See the warnings above."
    say "Next: bash verify.sh"
    say "Then: bash report.sh"
    exit 1
  fi
  say "Next: bash verify.sh"
  say "Then: bash report.sh"
  say "The guide is RUNBOOK.md."
}

main() {
  log_init
  check_pc
  install_basics
  install_rocm
  setup_python
  build_llama
  clone_repos
  download_model
  setup_pairing
  write_launchers
  finish
}

main "$@"
