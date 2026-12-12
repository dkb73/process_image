#!/bin/bash
# GCP first-boot bootstrap for fastpipe-deploy (Docker, NVIDIA toolkit, data disk layout).
# Does not build the image or start the container — run scripts/run-fastpipe-e2e.sh after the repo is on disk.
set -euo pipefail
exec > >(tee -a /var/log/fastpipe-bootstrap.log) 2>&1

DATA_MOUNT="/mnt/fastpipe-data"
MARKER="/var/lib/fastpipe-data-disk-ready"
BOOTSTRAP_MARKER="/var/lib/fastpipe-bootstrap-done"
REBOOT_MARKER="/var/lib/fastpipe-gpu-rebooted"

echo "=== fastpipe bootstrap $(date -Is) ==="

mount_data_disk() {
  mkdir -p "$DATA_MOUNT"
  if [ -f "$MARKER" ] && mountpoint -q "$DATA_MOUNT"; then
    return 0
  fi
  DATA_DEV=""
  for candidate in /dev/disk/by-id/google-fastpipe-data /dev/sdb; do
    if [ -b "$candidate" ]; then
      DATA_DEV="$candidate"
      break
    fi
  done
  if [ -z "$DATA_DEV" ]; then
    echo "WARN: data disk device not found; using $DATA_MOUNT on the boot disk" >&2
    mkdir -p "$DATA_MOUNT"
    return 0
  fi
  if ! blkid "$DATA_DEV" >/dev/null 2>&1; then
    mkfs.ext4 -F "$DATA_DEV"
  fi
  if ! grep -q "$DATA_MOUNT" /etc/fstab; then
    UUID=$(blkid -s UUID -o value "$DATA_DEV")
    echo "UUID=$UUID $DATA_MOUNT ext4 defaults,nofail 0 2" >> /etc/fstab
  fi
  mount -a || mount "$DATA_DEV" "$DATA_MOUNT"
  touch "$MARKER"
  echo "Data disk mounted at $DATA_MOUNT"
}

mount_data_disk
mkdir -p \
  "$DATA_MOUNT/models" \
  "$DATA_MOUNT/tensorrt" \
  "$DATA_MOUNT/engines" \
  "$DATA_MOUNT/config" \
  "$DATA_MOUNT/clips" \
  "$DATA_MOUNT/workspace"

if [ -f "$BOOTSTRAP_MARKER" ] && command -v nvidia-smi >/dev/null 2>&1 && command -v docker >/dev/null 2>&1; then
  nvidia-smi -L >/dev/null 2>&1 || true
  echo "=== Bootstrap already complete $(date -Is) ==="
  exit 0
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl gnupg lsb-release git python3 python3-pip

# --- Docker Engine ---
install -m 0755 -d /etc/apt/keyrings
if [ ! -f /etc/apt/keyrings/docker.gpg ]; then
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
fi
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io docker-compose-plugin

# --- NVIDIA driver (GCE: use cuda_installer, not deprecated install_gpu_driver.py) ---
if ! nvidia-smi -L >/dev/null 2>&1; then
  echo "Installing NVIDIA driver with Google cuda_installer (binary, lts branch)…"
  curl -fsSL -o /tmp/cuda_installer.pyz \
    https://storage.googleapis.com/compute-gpu-installation-us/installer/latest/cuda_installer.pyz
  python3 /tmp/cuda_installer.pyz install_driver --installation-mode=binary --installation-branch=lts \
    || echo "WARN: cuda_installer returned non-zero (often needs a reboot and a second run)"
fi

if ! nvidia-smi -L >/dev/null 2>&1; then
  if [ ! -f "$REBOOT_MARKER" ]; then
    touch "$REBOOT_MARKER"
    echo "nvidia-smi still missing. Rebooting once, then startup will run cuda_installer again."
    reboot
    exit 0
  fi
  echo "FATAL: nvidia-smi missing after driver install and one reboot. GPU pipeline cannot run." >&2
  echo "On the VM run: sudo python3 /tmp/cuda_installer.pyz install_driver --installation-mode=binary --installation-branch=lts" >&2
  exit 1
fi
echo "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"

# --- NVIDIA Container Toolkit (compute + utility + video for NVDEC) ---
if [ ! -f /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg ]; then
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
fi
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list
apt-get update
apt-get install -y --no-install-recommends nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker

# The container writes engines as uid 10001.
chown 10001:10001 "$DATA_MOUNT/engines"
# OS Login users (gcloud ssh/scp) are not ubuntu; they must write under workspace/.
chmod 0777 "$DATA_MOUNT/workspace"
chmod 0777 "$DATA_MOUNT/clips"
touch "$BOOTSTRAP_MARKER"

# Outbound HTTPS (443) is required for rec_edgeface_s.onnx and NVIDIA apt. The NVIDIA site root returns 404; probe paths we actually fetch.
NVIDIA_REPO_PROBE="https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb"
for url in https://github.com "$NVIDIA_REPO_PROBE"; do
  if curl -fsS --max-time 20 -o /dev/null "$url"; then
    echo "HTTPS OK: $url"
  else
    echo "WARN: HTTPS to $url failed. Model download and TensorRT install will fail until outbound 443 works." >&2
  fi
done

echo "=== Bootstrap complete $(date -Is) ==="
echo "Next: sync the repo to $DATA_MOUNT/workspace/process_image_temp and run terraform_draft/terraform/scripts/run-fastpipe-e2e.sh"
echo "Models dir: $DATA_MOUNT/models (script copies det_r384.onnx from the repo and downloads rec_edgeface_s.onnx)"
