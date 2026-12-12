#!/bin/bash
# Install SonicWall NetExtender on the GPU VM. Does not log in.
# Run once over SSH, as root, only when told to. Do not put this in the instance startup script:
# the running VM already exited startup because /var/lib/fastpipe-bootstrap-done exists.
set -euo pipefail
exec > >(tee -a /var/log/fastpipe-netextender-install.log) 2>&1

NX_URL="https://software.sonicwall.com/NetExtender/NetExtender-linux-amd64-10.3.6-39.tar.gz"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl tar openssl iproute2 python3

if ! command -v nxcli >/dev/null 2>&1; then
  curl -fsSL "$NX_URL" -o /tmp/netextender.tgz
  mkdir -p /tmp/netextender
  tar -xzf /tmp/netextender.tgz -C /tmp/netextender
  installer="$(find /tmp/netextender -name install.sh | head -n1)"
  if [[ -z "$installer" ]]; then
    echo "NetExtender install.sh not found in the tarball"
    ls -la /tmp/netextender
    exit 1
  fi
  chmod +x "$installer"
  (cd "$(dirname "$installer")" && ./install.sh)
fi

install -m 0755 /mnt/fastpipe-data/workspace/process_image/terraform_draft/terraform/scripts/connect-vpn.sh /usr/local/sbin/connect-vpn.sh
systemctl enable NEService || true
systemctl start NEService || true
echo "Installed. Disconnect the laptop NetExtender first. Then, once: sudo /usr/local/sbin/connect-vpn.sh"
