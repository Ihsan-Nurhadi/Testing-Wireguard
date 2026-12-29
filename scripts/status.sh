#!/usr/bin/env bash
set -euo pipefail

NOW="$(date +%s)"
TOTAL=0
ACTIVE=0
TOTAL_RX=0
TOTAL_TX=0

while read -r ns _; do
  [ -z "$ns" ] && continue
  case "$ns" in
    c-*) ;;
    *) continue ;;
  esac

  TOTAL=$((TOTAL + 1))
  IFACE="wg-${ns#c-}"

  # Ambil timestamp handshake terakhir
  HS="$(ip netns exec "$ns" wg show "$IFACE" latest-handshakes 2>/dev/null | awk '{print $2}' || echo 0)"
  HS="${HS:-0}"
  if [ "$HS" -gt 0 ] 2>/dev/null; then
    AGE=$((NOW - HS))
    if [ "$AGE" -le 180 ]; then
      ACTIVE=$((ACTIVE + 1))
    fi
  fi

  # Ambil total byte RX & TX
  read -r RX TX < <(ip netns exec "$ns" wg show "$IFACE" transfer 2>/dev/null | awk '{rx+=$2; tx+=$3} END {print rx+0, tx+0}' || echo "0 0")
  TOTAL_RX=$((TOTAL_RX + RX))
  TOTAL_TX=$((TOTAL_TX + TX))
done < <(ip netns list 2>/dev/null || true)

RX_MB="$(awk -v b="$TOTAL_RX" 'BEGIN {printf "%.2f", b/1048576}')"
TX_MB="$(awk -v b="$TOTAL_TX" 'BEGIN {printf "%.2f", b/1048576}')"
LOAD="$(awk '{print $1", "$2", "$3}' /proc/loadavg 2>/dev/null || echo 'n/a')"
MEM="$(free -m 2>/dev/null | awk '/Mem:/ {printf "%s/%sMB", $3, $2}' || echo 'n/a')"

echo "[$(date '+%H:%M:%S')] Peers: ${TOTAL} | Handshake Aktif (<180s): ${ACTIVE}/${TOTAL} | RX: ${RX_MB}MB | TX: ${TX_MB}MB | Mem: ${MEM} | Load: ${LOAD}"
