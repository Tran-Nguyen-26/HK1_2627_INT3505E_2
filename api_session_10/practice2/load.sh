#!/usr/bin/env bash
# Bắn traffic vào POST /orders để dashboard RED có dữ liệu.
# Dùng: ./load.sh [số_giây=120] [số_luồng=5] [base_url=http://localhost:8000]
set -u
DURATION="${1:-120}"
WORKERS="${2:-5}"
BASE="${3:-http://localhost:8000}"
END=$(( $(date +%s) + DURATION ))

echo "Gửi traffic tới $BASE/orders trong ${DURATION}s với $WORKERS luồng..."
worker() {
  while [ "$(date +%s)" -lt "$END" ]; do
    curl -s -o /dev/null -w "%{http_code}\n" -X POST "$BASE/orders"
  done
}
for _ in $(seq 1 "$WORKERS"); do worker & done | sort | uniq -c | awk '{print "  HTTP " $2 ": " $1 " request"}'
wait
