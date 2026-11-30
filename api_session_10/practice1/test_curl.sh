#!/usr/bin/env bash
# Tự kiểm thử app_secure.py bằng curl (app đang chạy ở terminal khác).
# Dùng: ./test_curl.sh [https://127.0.0.1:5000]
set -u
cd "$(dirname "$0")"
BASE="${1:-https://127.0.0.1:5000}"

# Tự nạp .env (JWT_SECRET phải trùng với server đang chạy)
if [ -f .env ]; then set -a; source .env; set +a; fi
if [ -z "${JWT_SECRET:-}" ]; then
  echo "Thiếu JWT_SECRET: tạo .env từ .env.example (giống server)" >&2; exit 1
fi

# Ưu tiên venv của session này
if [ -z "${PYTHON:-}" ]; then
  for v in venv ../venv; do [ -x "$v/bin/python" ] && PYTHON="$v/bin/python" && break; done; [ -n "${PYTHON:-}" ] || PYTHON=python3
fi
PY="$PYTHON"
"$PY" -c "import jwt" 2>/dev/null || { echo "Python '$PY' chưa có PyJWT" >&2; exit 1; }
CURL=(curl -sk -o /dev/null -w "%{http_code}")   # -k: chấp nhận cert tự ký (adhoc)

call() {  # call <token|""> <json>
  local auth=()
  [ -n "$1" ] && auth=(-H "Authorization: Bearer $1")
  "${CURL[@]}" -X POST "$BASE/items" "${auth[@]}" \
    -H "Content-Type: application/json" -d "$2"
}

check() {  # check <tên> <mong đợi> <thực tế>
  local mark="PASS"; [ "$2" == "$3" ] || mark="FAIL"
  printf "%-4s  %-42s expect %s  got %s\n" "$mark" "$1" "$2" "$3"
}

GOOD=$($PY gen_token.py --sub "alice-$RANDOM")
echo "== Headers của 1 request hợp lệ =="
curl -sk -i -X POST "$BASE/items" -H "Authorization: Bearer $GOOD" \
  -H "Content-Type: application/json" -d '{"name":"book"}' \
  | grep -iE "^(HTTP|strict-transport|content-security|x-content-type|x-frame|cache-control|x-ratelimit)"
echo

echo "== 401: thiếu / sai / hết hạn token =="
check "thiếu token"             401 "$(call "" '{"name":"book"}')"
check "token sai chữ ký"        401 "$(call "$($PY gen_token.py --wrong-secret)" '{"name":"book"}')"
check "token hết hạn"           401 "$(call "$($PY gen_token.py --expired)" '{"name":"book"}')"
check "token thiếu exp"         401 "$(call "$($PY gen_token.py --no-exp)" '{"name":"book"}')"

echo "== 400: JSON không hợp lệ =="
check "name rỗng"               400 "$(call "$GOOD" '{"name":""}')"
check "name > 64 ký tự"         400 "$(call "$GOOD" "{\"name\":\"$(printf 'a%.0s' {1..65})\"}")"
check "name không phải string"  400 "$(call "$GOOD" '{"name":123}')"

echo "== 201 rồi 429: cùng user gửi liên tục (limit 10/phút) =="
USER=$($PY gen_token.py --sub "bob-$RANDOM")
for i in $(seq 1 11); do
  code=$(call "$USER" '{"name":"book"}')
  [ "$i" -le 10 ] && exp=201 || exp=429
  check "request #$i" "$exp" "$code"
done
