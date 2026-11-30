#!/usr/bin/env bash
# Traffic hỗn hợp vào Books API để dashboard RED có dữ liệu.
# Dùng: ./load.sh [số_giây=180] [số_luồng=6] [base_url=http://localhost:8001]
set -u
DURATION="${1:-180}"; WORKERS="${2:-6}"; BASE="${3:-http://localhost:8001}"
END=$(( $(date +%s) + DURATION ))

worker() {
  while [ "$(date +%s)" -lt "$END" ]; do
    r=$((RANDOM % 10))
    if   [ $r -lt 3 ]; then curl -s -o /dev/null -w "POST   /books      %{http_code}\n" -X POST "$BASE/books" \
                              -H 'Content-Type: application/json' -d "{\"title\":\"Book $RANDOM\"}"
    elif [ $r -lt 6 ]; then curl -s -o /dev/null -w "GET    /books      %{http_code}\n" "$BASE/books"
    elif [ $r -lt 9 ]; then curl -s -o /dev/null -w "GET    /books/<id> %{http_code}\n" "$BASE/books/$((RANDOM % 300 + 1))"
    else                    curl -s -o /dev/null -w "DELETE /books/<id> %{http_code}\n" -X DELETE "$BASE/books/$((RANDOM % 300 + 1))"
    fi
  done
}
echo "Gửi traffic tới $BASE trong ${DURATION}s với $WORKERS luồng..."
for _ in $(seq 1 "$WORKERS"); do worker & done | sort | uniq -c | sort -k2 | awk '{printf "  %-7s %-11s HTTP %s: %s request\n", $2, $3, $4, $1}'
wait
