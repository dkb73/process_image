#!/bin/bash
# End-to-end fastpipe on the GPU VM (matches docs/docker.md).
# Run as root on Ubuntu 24.04 after terraform bootstrap and the repo is on the data disk.
#
#   sudo bash run-fastpipe-e2e.sh
#
# Copies det_r384.onnx from the repo. Downloads rec_edgeface_s.onnx (not in git).
#
# Optional env:
#   FP_BUILD_JOBS    Docker build parallelism (default 2 — safe on n1-standard-8).
#   FP_SELFCHECK     1 = load engines at startup (adds ~7s; recommended on first bring-up).
#   SKIP_TRT_INSTALL 1 = skip apt TensorRT install.
#   SKIP_BUILD       1 = skip docker build (image fastpipe:local already exists).
#   SKIP_UP          1 = skip compose up.
set -euo pipefail

DATA_MOUNT="${DATA_MOUNT:-/mnt/fastpipe-data}"
REPO="${REPO:-$DATA_MOUNT/workspace/process_image}"
MODELS_DIR="${FP_MODELS_DIR:-$DATA_MOUNT/models}"
TENSORRT_DIR="${FP_TENSORRT_DIR:-$DATA_MOUNT/tensorrt}"
ENGINES_DIR="${FP_ENGINES_DIR:-$DATA_MOUNT/engines}"
DEPLOY="$REPO/fastpipe-dev/deploy"
FP_BUILD_JOBS="${FP_BUILD_JOBS:-2}"
FP_SELFCHECK="${FP_SELFCHECK:-1}"
FP_PUBLISH="${FP_PUBLISH:-127.0.0.1:8765}"
REC_URL="${FP_REC_URL:-https://github.com/yakhyo/edgeface-onnx/releases/download/weights/edgeface_s_gamma_05.onnx}"
NVIDIA_HTTPS_PROBE="${NVIDIA_HTTPS_PROBE:-https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb}"
DET_SRC="$REPO/fastpipe-dev/models/det_r384.onnx"
DET_URL="${FP_DET_URL:-}"
STEPS=5
STEP_N=0

log() { echo "[run-fastpipe-e2e] $*" >&2; }

step() {
  STEP_N=$((STEP_N + 1))
  echo "" >&2
  echo "======== [$STEP_N/$STEPS] $* ========" >&2
}

progress_wait() {
  local label=$1 elapsed=$2 budget=$3
  local pct=$((elapsed * 100 / budget))
  [ "$pct" -gt 100 ] && pct=100
  local width=30
  local filled=$((pct * width / 100))
  local empty=$((width - filled))
  local bar
  bar=$(printf '%*s' "$filled" '' | tr ' ' '#')
  bar=${bar}$(printf '%*s' "$empty" '' | tr ' ' '-')
  printf '\r%s [%s] %3d%%  %ds / %ds' "$label" "$bar" "$pct" "$elapsed" "$budget" >&2
}

if [ "$(id -u)" -ne 0 ]; then
  log "run as root: sudo bash $0"
  exit 1
fi

if [ ! -d "$DEPLOY" ]; then
  log "REPO must be this repository (fastpipe-dev/deploy missing at $REPO)"
  exit 1
fi

# Windows checkouts often use CRLF; bash on Linux fails with set: invalid option / $'do\r'.
log "normalizing LF in shell scripts under $REPO"
find "$REPO" -name '*.sh' -type f -print0 | xargs -0 -r sed -i 's/\r$//'

CLIPS_DIR="${FP_CLIPS_DIR:-$DATA_MOUNT/clips}"
mkdir -p "$MODELS_DIR" "$TENSORRT_DIR" "$ENGINES_DIR" "$DATA_MOUNT/config" "$CLIPS_DIR"

require_https() {
  local url=$1
  if ! curl -fsSI --max-time 25 "$url" >/dev/null; then
    log "HTTPS check failed: $url"
    log "The VM needs outbound TCP 443 (default VPC allows it). Fix routing or firewall, then retry."
    exit 1
  fi
  log "HTTPS OK: $url"
}

step "models and outbound HTTPS"
require_https "https://github.com"
require_https "$NVIDIA_HTTPS_PROBE"
fetch() {
  local url=$1 dest=$2
  if [ -s "$dest" ]; then
    log "already present: $dest"
    return 0
  fi
  if [ -z "$url" ]; then
    log "missing $dest and no URL was set"
    return 1
  fi
  log "downloading $url"
  curl -fL --retry 3 --retry-delay 2 --progress-bar -o "$dest.partial" "$url"
  mv "$dest.partial" "$dest"
  log "saved $dest ($(du -h "$dest" | awk '{print $1}'))"
}

if [ -s "$MODELS_DIR/det_r384.onnx" ]; then
  log "already present: $MODELS_DIR/det_r384.onnx"
elif [ -s "$DET_SRC" ]; then
  cp -p "$DET_SRC" "$MODELS_DIR/det_r384.onnx"
  log "copied detector from $DET_SRC ($(du -h "$MODELS_DIR/det_r384.onnx" | awk '{print $1}'))"
elif ! fetch "$DET_URL" "$MODELS_DIR/det_r384.onnx"; then
  log "det_r384.onnx not in the repo at $DET_SRC and FP_DET_URL is empty"
  exit 1
fi

fetch "$REC_URL" "$MODELS_DIR/rec_edgeface_s.onnx"

if ! nvidia-smi -L >/dev/null 2>&1; then
  log "nvidia-smi failed — install/reboot GPU driver first (see /var/log/fastpipe-bootstrap.log)"
  exit 1
fi
log "GPU: $(nvidia-smi --query-gpu=name,compute_cap --format=csv,noheader | head -1)"
if ! ldconfig -p 2>/dev/null | grep -q libnvcuvid; then
  log "WARN: libnvcuvid not on the host. H.264 NVDEC can fail. Browser-pushed video may still work."
fi

if [ "${SKIP_TRT_INSTALL:-0}" != "1" ]; then
  step "CUDA apt key and TensorRT"
  if [ ! -e "$TENSORRT_DIR/lib/libnvinfer.so.10" ]; then
    if [ ! -f /usr/share/keyrings/cuda-archive-keyring.gpg ]; then
      log "installing NVIDIA CUDA keyring (required by wsl_trt_install.sh)"
      curl -fL --retry 3 --progress-bar -o /tmp/cuda-keyring.deb \
        https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb
      dpkg -i /tmp/cuda-keyring.deb
    fi
    log "installing TensorRT 10 from NVIDIA apt (fastpipe/setup/wsl_trt_install.sh)…"
    bash "$REPO/fastpipe/setup/wsl_trt_install.sh"
    bash "$DEPLOY/host_tensorrt.sh" "$TENSORRT_DIR"
  else
    log "TensorRT layout already at $TENSORRT_DIR"
  fi
else
  step "TensorRT (skipped)"
  log "SKIP_TRT_INSTALL=1"
  [ -e "$TENSORRT_DIR/lib/libnvinfer.so.10" ] || {
    log "run host_tensorrt.sh or install TensorRT first"
    exit 1
  }
fi

export FP_MODELS_DIR="$MODELS_DIR"
export FP_TENSORRT_DIR="$TENSORRT_DIR"
export FP_BUILD_JOBS
export FP_SELFCHECK
export FP_PUBLISH
export FP_MAX_CAMS="${FP_MAX_CAMS:-16}"

COMPOSE_FILE="$DEPLOY/docker-compose.yml"
OVERRIDE="$DATA_MOUNT/fastpipe-compose.override.yml"

cat >"$OVERRIDE" <<EOF
services:
  fastpipe:
    volumes:
      - ${MODELS_DIR}:/models:ro
      - ${TENSORRT_DIR}:/opt/tensorrt:ro
      - ${ENGINES_DIR}:/opt/fastpipe/engines
      - ${CLIPS_DIR}:/clips:ro
EOF

step "engines directory owner (uid 10001)"
chown 10001:10001 "$ENGINES_DIR"
chmod 775 "$ENGINES_DIR"

if [ "${SKIP_BUILD:-0}" != "1" ]; then
  step "docker build (layer log is the progress; often 30+ minutes the first time)"
  log "building fastpipe:local — CMakeLists targets 75 and 86 (T4 and L4). JOBS=$FP_BUILD_JOBS"
  build_args=(
    -f "$DEPLOY/Dockerfile" -t fastpipe:local
    --build-arg TENSORRT=host
    --build-arg "JOBS=$FP_BUILD_JOBS"
  )
  if docker build --help 2>&1 | grep -qE '(^|[[:space:]])--progress([[:space:],]|$)'; then
    docker build --progress=plain "${build_args[@]}" "$REPO"
  else
    docker build "${build_args[@]}" "$REPO"
  fi
else
  step "docker build (skipped)"
  log "SKIP_BUILD=1"
fi

if [ "${SKIP_UP:-0}" != "1" ]; then
  step "container start, then wait for /readyz (bar is time against a 15 min budget)"
  log "first start builds TensorRT engines inside the container"
  docker compose -f "$COMPOSE_FILE" -f "$OVERRIDE" up -d --no-build
  budget=900
  start_ts=$(date +%s)
  while true; do
    now=$(date +%s)
    elapsed=$((now - start_ts))
    progress_wait "readyz" "$elapsed" "$budget"
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8765/readyz || true)
    if [ "$code" = "200" ]; then
      echo "" >&2
      log "/readyz returned 200 after ${elapsed}s"
      break
    fi
    if [ "$elapsed" -ge "$budget" ]; then
      echo "" >&2
      log "/readyz still not 200 after ${budget}s. Last HTTP code: ${code:-none}"
      docker compose -f "$COMPOSE_FILE" -f "$OVERRIDE" logs --tail 80 || true
      exit 1
    fi
    sleep 15
  done
else
  step "container start (skipped)"
  log "SKIP_UP=1"
fi

log "done"
