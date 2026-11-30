#!/usr/bin/env bash
# Chứng minh 4 lớp bảo vệ bằng curl (server đang chạy ở terminal khác).
# Dùng: ./demo_curl.sh [https://127.0.0.1:5000]
# Lưu ý: login bị giới hạn 5/phút theo (IP, email) -> chạy lại ngay sẽ gặp 429;
#        đợi 1 phút hoặc restart server (storage memory:// reset).
set -u
cd "$(dirname "$0")"
[ -f .env ] && { set -a; source .env; set +a; }
BASE="${1:-https://127.0.0.1:${PORT:-5000}}"
PASS_N=0; FAIL_N=0

# req METHOD PATH TOKEN [DATA] [CONTENT_TYPE] -> đặt biến CODE, BODY
req() {
  local args=(-sk -X "$1" "$BASE$2" -w $'\n%{http_code}')
  [ -n "${3:-}" ] && args+=(-H "Authorization: Bearer $3")
  [ -n "${4:-}" ] && args+=(-H "Content-Type: ${5:-application/json}" --data-binary "$4")
  local out; out=$(curl "${args[@]}")
  CODE="${out##*$'\n'}"; BODY="${out%$'\n'*}"; BODY="${BODY%$'\n'}"
}
check() {  # check "mô tả" EXPECTED_CODE
  local mark="PASS"
  if [ "$CODE" == "$2" ]; then PASS_N=$((PASS_N+1)); else mark="FAIL"; FAIL_N=$((FAIL_N+1)); fi
  printf "  [%s] %-52s -> %s  %.90s\n" "$mark" "$1" "$CODE" "$BODY"
}
jget() { python3 -c 'import sys,json;print(json.loads(sys.argv[1])[sys.argv[2]])' "$BODY" "$1"; }
login_as() {  # login_as EMAIL -> in access token (và refresh vào biến REFRESH_<user>)
  req POST /auth/login "" "{\"email\":\"$1\",\"password\":\"$SEED_PASSWORD\"}"
  if [ "$CODE" != "200" ]; then
    echo "Login $1 thất bại ($CODE: $BODY). Nếu là 429: đợi 1 phút hoặc restart server." >&2; exit 1
  fi
}
section() { printf "\n\033[1m== %s ==\033[0m\n" "$1"; }

curl -sk -o /dev/null "$BASE/healthz" || { echo "Không kết nối được $BASE — server đã chạy chưa?"; exit 1; }

# ---------------------------------------------------------------------------
section "LỚP 1 · AUTH (JWT + scope + chống BOLA + revoke)"
req GET /posts ""
check "GET /posts không token" 401
req POST /auth/login "" '{"email":"an@vnu.edu.vn","password":"wrong-password"}'
check "Login sai mật khẩu (lỗi chung)" 401
req POST /auth/login "" '{"email":"ghost@vnu.edu.vn","password":"wrong-password"}'
check "Login email không tồn tại (cùng lỗi)" 401

login_as an@vnu.edu.vn;   AN=$(jget access); AN_REFRESH=$(jget refresh)
check "Login an@vnu.edu.vn" 200
login_as binh@vnu.edu.vn; BINH=$(jget access)
login_as chi@vnu.edu.vn;  CHI=$(jget access)

req GET /posts "${AN%.*}.chu-ky-gia-mao"
check "Token bị sửa chữ ký" 401
req GET /posts "$AN_REFRESH"
check "Dùng refresh token thay access token" 401
req POST /posts "$CHI" '{"title":"Hi","content":"from chi"}'
check "chi (chỉ posts:read) tạo post" 403

req POST /posts "$AN" '{"title":"Public post","content":"Xin chào"}'
check "an tạo post public" 201; PUB=$(jget id)
req POST /posts "$AN" '{"title":"Private post","content":"Bí mật","visibility":"private"}'
check "an tạo post private" 201; PRIV=$(jget id)
req GET "/posts/$PRIV" "$AN"
check "an đọc post private của mình" 200
req PATCH "/posts/$PUB" "$AN" '{"title":"Public post (edited)"}'
check "an sửa post của mình" 200
req GET "/posts/$PRIV" "$BINH"
check "BOLA: binh đọc post private của an" 404
req PATCH "/posts/$PUB" "$BINH" '{"title":"hacked"}'
check "BOLA: binh sửa post của an" 403
req DELETE "/posts/$PUB" "$BINH"
check "BOLA: binh xoá post của an" 403
req DELETE "/posts/$PUB" "$AN"
check "an xoá post của mình" 204

req POST /auth/refresh "$AN_REFRESH"
check "Refresh lấy access mới" 200
req POST /auth/logout "$AN_REFRESH"
check "Logout (thu hồi refresh token)" 204
req POST /auth/refresh "$AN_REFRESH"
check "Refresh bằng token đã thu hồi" 401

# ---------------------------------------------------------------------------
section "LỚP 2 · TALISMAN (HTTPS + security headers)"
curl -sk -i -X GET "$BASE/posts" -H "Authorization: Bearer $AN" \
  | grep -iE "^(HTTP|strict-transport|content-security|x-frame|x-content-type|referrer-policy|cache-control)" \
  | sed 's/^/  /'
HDRS=$(curl -sk -D - -o /dev/null "$BASE/posts" -H "Authorization: Bearer $AN")
for h in "Strict-Transport-Security: max-age=31536000" "Content-Security-Policy: default-src 'none'" \
         "X-Frame-Options: DENY" "X-Content-Type-Options: nosniff" "Referrer-Policy: no-referrer" \
         "Cache-Control: no-store"; do
  CODE=$(grep -qi "^$h" <<<"$HDRS" && echo ok || echo missing); BODY=""
  check "Header $h" ok
done
CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${PORT:-5000}/healthz" 2>/dev/null); BODY="(server chỉ nhận TLS)"
check "Gọi bằng http:// thuần bị từ chối" 000

# ---------------------------------------------------------------------------
section "LỚP 4 · INPUT VALIDATION (pydantic strict, extra=forbid)"
req POST /posts "$AN" '{"title":"","content":"x"}';                         check "title rỗng" 400
req POST /posts "$AN" "{\"title\":\"$(printf 'a%.0s' {1..121})\",\"content\":\"x\"}"; check "title > 120 ký tự" 400
req POST /posts "$AN" '{"title":123,"content":"x"}';                        check "title sai kiểu (số)" 400
req POST /posts "$AN" '{"title":"t","content":"x","visibility":"friends"}'; check "visibility ngoài enum" 400
req POST /posts "$AN" '{"title":"t","content":"x","owner_id":2}';           check "Mass assignment owner_id" 400
req POST /posts "$AN" 'title=t&content=x' 'application/x-www-form-urlencoded'; check "Body không phải JSON" 415
req GET "/posts?limit=1000" "$AN";                                          check "limit=1000 (tối đa 50)" 400
req POST /auth/login "" '{"email":"not-an-email","password":"12345678"}';   check "Email sai định dạng" 400
req POST /posts "$AN" "{\"title\":\"t\",\"content\":\"$(head -c 20000 /dev/zero | tr '\0' x)\"}"; check "Body 20KB (> 16KB)" 413
req POST /posts "$AN" "{\"title\":\"x'); DROP TABLE posts; --\",\"content\":\"sqli\"}"; check "SQL injection lưu như text thường" 201
req GET /posts "$AN";                                                       check "Bảng posts vẫn còn nguyên" 200

# ---------------------------------------------------------------------------
section "LỚP 3 · RATE LIMIT (Flask-Limiter)"
N=0
for i in $(seq 1 25); do
  req POST /posts "$BINH" '{"title":"spam","content":"spam"}'
  [ "$CODE" == "429" ] && { N=$i; break; }
done
printf "  binh tạo post liên tục: 201 x%d, request #%d -> %s\n" "$((N-1))" "$N" "$CODE"
check "Ghi quá 20/phút cùng user" 429
req POST /posts "$AN" '{"title":"ok","content":"an vẫn ghi được"}'
check "User khác (an) vẫn ghi được" 201
echo "  Header khi bị chặn:"
curl -sk -i -X POST "$BASE/posts" -H "Authorization: Bearer $BINH" -H "Content-Type: application/json" \
  -d '{"title":"t","content":"x"}' | grep -iE "^(HTTP|x-ratelimit|retry-after)" | sed 's/^/    /'

for i in $(seq 1 10); do
  req POST /auth/login "" '{"email":"an@vnu.edu.vn","password":"brute-force-guess"}'
  [ "$CODE" == "429" ] && break
done
printf "  Brute-force login: bị chặn ở lần thử #%d\n" "$i"
check "Login sai liên tục (5/phút mỗi tài khoản)" 429
req POST /auth/login "" "{\"email\":\"an@vnu.edu.vn\",\"password\":\"$SEED_PASSWORD\"}"
check "Đúng mật khẩu cũng phải đợi" 429

printf "\n\033[1mKết quả: %d PASS, %d FAIL\033[0m\n" "$PASS_N" "$FAIL_N"
[ "$FAIL_N" -eq 0 ]
