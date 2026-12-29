#!/usr/bin/env bash
set -euo pipefail

TMP_DIR="/tmp/wg-stress"
PID_FILE="${TMP_DIR}/traffic.pids"

# Hentikan semua proses traffic background
if [ -f "$PID_FILE" ]; then
  while read -r pid; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done < "$PID_FILE"
  rm -f "$PID_FILE"
fi

# Hapus semua network namespace dummy
while read -r ns _; do
  [ -z "$ns" ] && continue
  case "$ns" in
    c-*) ip netns del "$ns" 2>/dev/null || true ;;
  esac
done < <(ip netns list 2>/dev/null || true)

# Hapus sisa interface wg-* di root netns jika ada
for iface in $(ip -o link show 2>/dev/null | awk -F': ' '{print $2}' | cut -d@ -f1 | grep '^wg-' || true); do
  ip link del dev "$iface" 2>/dev/null || true
done

rm -rf "$TMP_DIR"
echo "[cleanup] Selesai membersihkan namespaces & interfaces."
