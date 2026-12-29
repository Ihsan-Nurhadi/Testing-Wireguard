#!/usr/bin/env bash
set -euo pipefail

OUTPUT_DIR="${OUTPUT_DIR:-/app/output}"
CLIENTS_JSON="${OUTPUT_DIR}/clients.json"
SYNC_MODE="${SYNC_MODE:-wg-easy}"
ACTION="${ACTION:-run}"
TRAFFIC_MODE="${TRAFFIC_MODE:-ping}"
PING_INTERVAL="${PING_INTERVAL:-5}"
TRAFFIC_HTTP_URL="${TRAFFIC_HTTP_URL:-http://10.8.0.1/}"
HTTP_INTERVAL="${HTTP_INTERVAL:-5}"
RAMP_UP_DELAY="${RAMP_UP_DELAY:-0.05}"
STATUS_INTERVAL="${STATUS_INTERVAL:-10}"
TMP_DIR="/tmp/wg-stress"
PID_FILE="${TMP_DIR}/traffic.pids"

cleanup_and_exit() {
  echo ""
  echo "[entrypoint] Menerima sinyal berhenti, membersihkan namespaces & interfaces..."
  /app/scripts/cleanup.sh
  exit 0
}

trap cleanup_and_exit SIGTERM SIGINT

check_wg_support() {
  local test_if="wg-probe-$$"
  if ip link add dev "$test_if" type wireguard 2>/dev/null; then
    ip link del dev "$test_if" 2>/dev/null || true
    echo "[check] Kernel WireGuard tersedia."
  else
    echo "[check] ERROR: Gagal membuat interface WireGuard (ip link add type wireguard)." >&2
    echo "[check] Pastikan host Linux memiliki kernel >= 5.6 atau modul 'wireguard' ter-load," >&2
    echo "[check] dan container dijalankan dengan cap_add NET_ADMIN + SYS_ADMIN." >&2
    exit 1
  fi
}

resolve_endpoint_ip() {
  local host="$1"
  python3 - "$host" <<'PY'
import socket, sys
try:
    print(socket.gethostbyname(sys.argv[1]))
except socket.gaierror as e:
    sys.stderr.write(str(e) + "\n")
    sys.exit(1)
PY
}

# Aksi khusus untuk menghapus semua dummy client dari GUI wg-easy
if [ "$ACTION" = "cleanup-remote" ]; then
  python3 /app/scripts/wg_easy_sync.py delete
  exit 0
fi

# Pastikan file clients.json tersedia sesuai SYNC_MODE
if [ "$SYNC_MODE" = "wg-easy" ]; then
  if [ ! -f "$CLIENTS_JSON" ] || [ "${FORCE_SYNC:-false}" = "true" ]; then
    python3 /app/scripts/wg_easy_sync.py sync
  fi
else
  if [ ! -f "$CLIENTS_JSON" ]; then
    python3 /app/scripts/generate.py
  fi
fi

if [ "$ACTION" = "generate" ]; then
  echo "[entrypoint] ACTION=generate selesai. File config siap di folder ./output/"
  if [ "$SYNC_MODE" = "generate" ]; then
    echo "[entrypoint] Tambahkan peer ke container wg-easy dengan:"
    echo "  docker exec -i wg-easy wg addconf wg0 /dev/stdin < output/server_peers.conf"
  fi
  exit 0
fi

# Ambil default server_public_key, endpoint_host, endpoint_port dari clients.json jika ada
JSON_META="$(python3 - "$CLIENTS_JSON" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(f"{d.get('endpoint_host','')}|{d.get('endpoint_port','')}|{d.get('server_public_key','')}|{d.get('allowed_ips','')}|{d.get('keepalive',25)}")
PY
)"
IFS='|' read -r J_HOST J_PORT J_PUB J_ALLOWED J_KA <<< "$JSON_META"

ENDPOINT_HOST="${WG_ENDPOINT_HOST:-$J_HOST}"
ENDPOINT_PORT="${WG_ENDPOINT_PORT:-$J_PORT}"
SERVER_PUBKEY="${WG_SERVER_PUBLIC_KEY:-$J_PUB}"
WG_ALLOWED_IPS="${WG_ALLOWED_IPS:-${J_ALLOWED:-10.8.0.0/24}}"
WG_KEEPALIVE="${WG_KEEPALIVE:-${J_KA:-25}}"
WG_SERVER_TUNNEL_IP="${WG_SERVER_TUNNEL_IP:-10.8.0.1}"

if [ -z "$SERVER_PUBKEY" ] || [ "$SERVER_PUBKEY" = "GANTI_DENGAN_PUBLIC_KEY_SERVER_WG_VPS" ]; then
  echo "[entrypoint] ERROR: WG_SERVER_PUBLIC_KEY kosong atau masih placeholder!" >&2
  exit 1
fi

if [ -z "$ENDPOINT_HOST" ] || [ -z "$ENDPOINT_PORT" ]; then
  echo "[entrypoint] ERROR: Endpoint host/port kosong! Periksa .env atau output/clients.json." >&2
  exit 1
fi

check_wg_support
/app/scripts/cleanup.sh >/dev/null 2>&1 || true

mkdir -p "$TMP_DIR"
: > "$PID_FILE"

ENDPOINT_IP="$(resolve_endpoint_ip "$ENDPOINT_HOST")"
echo "=========================================================="
echo " WireGuard Stress Test (Single Container + Multi-Netns)"
echo " Sync Mode  : ${SYNC_MODE}"
echo " Endpoint   : ${ENDPOINT_HOST} (${ENDPOINT_IP}):${ENDPOINT_PORT}"
echo " Traffic    : ${TRAFFIC_MODE}"
echo " Ramp-up    : ${RAMP_UP_DELAY}s per client"
echo " Keepalive  : ${WG_KEEPALIVE}s"
echo "=========================================================="

# Buat network namespace & interface WireGuard (pola resmi wg netns):
# Interface dibuat di root netns (tempat eth0 berada), lalu dipindahkan ke netns client.
python3 - "$CLIENTS_JSON" <<'PY' | while IFS='|' read -r NAME NS IFACE IP PRIV PSK; do
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
for c in data["clients"]:
    print(f"{c['name']}|{c['netns']}|{c['iface']}|{c['ip']}|{c['private_key']}|{c.get('preshared_key','')}")
PY
  KEY_FILE="${TMP_DIR}/${IFACE}.key"
  PSK_FILE="${TMP_DIR}/${IFACE}.psk"
  printf '%s\n' "$PRIV" > "$KEY_FILE"
  chmod 600 "$KEY_FILE"

  ip netns add "$NS"
  ip link add dev "$IFACE" type wireguard

  if [ -n "$PSK" ]; then
    printf '%s\n' "$PSK" > "$PSK_FILE"
    chmod 600 "$PSK_FILE"
    wg set "$IFACE" \
      private-key "$KEY_FILE" \
      peer "$SERVER_PUBKEY" \
      preshared-key "$PSK_FILE" \
      endpoint "${ENDPOINT_IP}:${ENDPOINT_PORT}" \
      allowed-ips "$WG_ALLOWED_IPS" \
      persistent-keepalive "$WG_KEEPALIVE"
    rm -f "$PSK_FILE"
  else
    wg set "$IFACE" \
      private-key "$KEY_FILE" \
      peer "$SERVER_PUBKEY" \
      endpoint "${ENDPOINT_IP}:${ENDPOINT_PORT}" \
      allowed-ips "$WG_ALLOWED_IPS" \
      persistent-keepalive "$WG_KEEPALIVE"
  fi
  rm -f "$KEY_FILE"

  # Pindahkan interface WireGuard ke dalam namespace client
  ip link set "$IFACE" netns "$NS"

  ip -n "$NS" addr add "${IP}/32" dev "$IFACE"
  ip -n "$NS" link set up dev lo
  ip -n "$NS" link set up dev "$IFACE"

  IFS=',' read -ra CIDRS <<< "$WG_ALLOWED_IPS"
  for cidr in "${CIDRS[@]}"; do
    cidr="$(echo "$cidr" | xargs)"
    [ -n "$cidr" ] && ip -n "$NS" route replace "$cidr" dev "$IFACE"
  done

  case "$TRAFFIC_MODE" in
    ping)
      (
        while true; do
          ip netns exec "$NS" ping -c 1 -W 2 "$WG_SERVER_TUNNEL_IP" >/dev/null 2>&1 || true
          sleep "$PING_INTERVAL"
        done
      ) &
      echo $! >> "$PID_FILE"
      ;;
    http)
      (
        while true; do
          ip netns exec "$NS" curl -sS --max-time 5 -o /dev/null "$TRAFFIC_HTTP_URL" >/dev/null 2>&1 || true
          sleep "$HTTP_INTERVAL"
        done
      ) &
      echo $! >> "$PID_FILE"
      ;;
    handshake)
      ;;
    *)
      echo "[entrypoint] WARN: TRAFFIC_MODE='${TRAFFIC_MODE}' tidak dikenal, fallback ke handshake."
      ;;
  esac

  if [ "$RAMP_UP_DELAY" != "0" ] && [ "$RAMP_UP_DELAY" != "0.0" ]; then
    sleep "$RAMP_UP_DELAY"
  fi
done

echo "[entrypoint] Semua dummy client sudah dijalankan! Memulai monitoring..."
echo "[entrypoint] Tekan Ctrl+C atau 'docker compose down' untuk menghentikan & cleanup."

while true; do
  /app/scripts/status.sh || true
  sleep "$STATUS_INTERVAL"
done
