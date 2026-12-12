#!/bin/bash
# One NetExtender login for the GPU VM. A failed attempt still records the flag so this
# script will not hammer the gateway (the account locks after about four wrong passwords).
# nxcli needs a PTY. A normal SSH pipe fails with "Failed to set terminal to raw mode".
set -euo pipefail

ENV_FILE="${1:-/mnt/fastpipe-data/config/netextender.env}"
FLAG_DIR=/var/lib/fastpipe-vpn
FLAG="$FLAG_DIR/nxcli-attempted"
LOG=/var/log/fastpipe-nxcli.log

mkdir -p "$FLAG_DIR"
touch "$LOG"
chmod 700 "$FLAG_DIR"
chmod 600 "$LOG"

log() { echo "$(date -Is) $*" | tee -a "$LOG"; }

if [[ -f "$FLAG" ]]; then
  log "Refusing a second login. $FLAG exists. After a 30-minute lockout, delete that file by hand and run this script once."
  exit 2
fi

if [[ ! -f "$ENV_FILE" ]]; then
  log "Missing $ENV_FILE"
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

: "${SONICWALL_HOST:?}"
: "${SONICWALL_PORT:?}"
: "${SONICWALL_DOMAIN:?}"
: "${SONICWALL_USER:?}"
: "${SONICWALL_PASSWORD:?}"
: "${SONICWALL_PROTOCOL:?}"
: "${SONICWALL_SERVER_CERT:?}"

if ! command -v nxcli >/dev/null; then
  log "nxcli is not installed. Run install-netextender.sh first."
  exit 1
fi

run_nx() {
  python3 -c 'import os, pty, sys; raise SystemExit(os.waitstatus_to_exitcode(pty.spawn(["nxcli", *sys.argv[1:]])))' "$@"
}

systemctl enable --now NEService >/dev/null 2>&1 || true
sleep 2
systemctl is-active --quiet NEService || {
  log "NEService is not running"
  systemctl status NEService --no-pager || true
  exit 1
}

normalize_fp() {
  echo "$1" | tr '[:lower:]' '[:upper:]' | tr -d ' :'
}

expected="$(normalize_fp "$SONICWALL_SERVER_CERT")"
actual_raw="$(echo | openssl s_client -connect "${SONICWALL_HOST}:${SONICWALL_PORT}" -servername "${SONICWALL_HOST}" 2>/dev/null | openssl x509 -noout -fingerprint -sha1 2>/dev/null || true)"
actual="$(normalize_fp "${actual_raw#*=}")"

if [[ -z "$actual" ]]; then
  log "Could not read the gateway certificate. Not sending the password."
  exit 1
fi

if [[ "$actual" != "$expected" ]]; then
  log "Certificate fingerprint mismatch. Expected $expected got $actual. Not sending the password."
  exit 1
fi

log "Certificate matches. Recording the one-shot flag, then connecting once."
date -Is > "$FLAG"
chmod 600 "$FLAG"

status_out="$(run_nx status || true)"
printf '%s\n' "$status_out" | tee -a "$LOG"
if echo "$status_out" | grep -qi "has been connected"; then
  log "Already connected. Not logging in again."
  exit 0
fi

redact() {
  python3 -c 'import sys; p=sys.argv[1]; print(sys.stdin.read().replace(p, "***"))' "$SONICWALL_PASSWORD"
}

set +e
run_nx connection del cctv >/dev/null 2>&1
add_out="$(run_nx connection add cctv -s "${SONICWALL_HOST}:${SONICWALL_PORT}" -u "$SONICWALL_USER" -d "$SONICWALL_DOMAIN" -v "$SONICWALL_PROTOCOL" --always-trust --force)"
printf '%s\n' "$add_out" | redact | tee -a "$LOG"
conn_out="$(run_nx connect cctv -p "$SONICWALL_PASSWORD" --always-trust)"
set -e
printf '%s\n' "$conn_out" | redact | tee -a "$LOG"

sleep 3
status_out="$(run_nx status || true)"
printf '%s\n' "$status_out" | tee -a "$LOG"

if echo "$status_out" | grep -qi "disconnected"; then
  log "Connect did not succeed. Do not retry until you know why. Wait 30 minutes if the gateway rejected the password."
  exit 1
fi
if ! echo "$status_out" | grep -qi "connected"; then
  log "Connect did not succeed. Do not retry until you know why. Wait 30 minutes if the gateway rejected the password."
  exit 1
fi

log "Connected."
ip -4 route | grep -E '192\.168\.31\.|192\.168\.10\.' | tee -a "$LOG" || true
exit 0
