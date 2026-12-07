#!/usr/bin/env bash
# Chạy các lệnh curl làm bằng chứng cho PHAN_TICH_GITHUB_API.md (không cần token, ~6 request).
# Dùng: ./demo_github_curl.sh            (chạy cả 6 phần)
#       ./demo_github_curl.sh 3          (chỉ chạy phần 3, tiện chụp từng ảnh)
set -u
cd "$(dirname "$0")"
API=https://api.github.com
H=(-H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" -A soa-homework)
ONLY="${1:-all}"
want() { [ "$ONLY" = all ] || [ "$ONLY" = "$1" ]; }
title() { printf "\n\033[1m== %s ==\033[0m\n" "$1"; }

if want 1; then
  title "1. Phân trang + rate limit + ETag + version (pattern 3, 9, 10, 11; anti-pattern A1)"
  echo '$ curl -D - -o /dev/null "…/repos/pallets/flask/issues?per_page=2&state=all"'
  curl -s -D - -o /dev/null "${H[@]}" "$API/repos/pallets/flask/issues?per_page=2&state=all" \
    | grep -iE "^(HTTP|link|etag|cache-control|x-ratelimit-(limit|remaining|used|resource)|x-github-api-version-selected)" \
    | sed -E 's/(after=)[^&>]{12,}/\1<cursor>/'
  echo "  -> Link có CẢ cursor (after=) lẫn page=2, chỉ có rel=\"next\" (A1)"
fi

if want 2; then
  title "2. Conditional request: ETag -> If-None-Match -> 304 (pattern 10)"
  ET=$(curl -s -D - -o /dev/null "${H[@]}" "$API/repos/pallets/flask" | grep -i '^etag' | cut -d' ' -f2 | tr -d '\r')
  echo "ETag nhận được: $ET"
  echo '$ curl -H "If-None-Match: <ETag>" …/repos/pallets/flask'
  curl -s -D - -o /dev/null "${H[@]}" -H "If-None-Match: $ET" "$API/repos/pallets/flask" | grep -iE "^(HTTP|etag)"
fi

if want 3; then
  title "3. Field mask không tồn tại: ?fields=name bị bỏ qua (anti-pattern A5)"
  echo '$ curl "…/repos/pallets/flask?fields=name"   # đếm số trường trả về'
  curl -s "${H[@]}" "$API/repos/pallets/flask?fields=name" -o /tmp/gh_repo.json
  python3 -I -c "
import json
raw = open('/tmp/gh_repo.json','rb').read()
d = json.loads(raw)
print(f'  xin 1 trường (fields=name) nhưng nhận {len(d)} trường, {len(raw):,} byte')
print('  vài trường đầu:', ', '.join(list(d)[:8]), '...')"
fi

if want 4; then
  title "4. Tham chiếu + nhúng không chọn lọc (pattern 7; anti-pattern A5)"
  curl -s "${H[@]}" "$API/repos/pallets/flask/issues?per_page=1&state=all" | python3 -I -c "
import sys, json
i = json.load(sys.stdin)[0]
print(f'  issue: {len(i)} trường; nhúng user: {len(i[\"user\"])} trường')
print('  URL tham chiếu:')
for k in ('url', 'repository_url', 'comments_url'):
    print(f'    {k}: {i[k]}')
print(f'  tổng trường *_url: issue={sum(k.endswith(\"_url\") for k in i)}, user={sum(k.endswith(\"_url\") for k in i[\"user\"])}')"
fi

if want 5; then
  title "5. Mô hình lỗi (pattern 12)"
  echo '$ curl -i …/repos/pallets/khong-ton-tai'
  curl -s -i "${H[@]}" "$API/repos/pallets/khong-ton-tai" | sed -n '1p;/^{/,$p'
fi

if want 6; then
  title "6. Số liệu từ OpenAPI spec (pattern 1, 8; anti-pattern A1–A6)"
  SPEC="${TMPDIR:-/tmp}/github-api.json"
  if [ ! -s "$SPEC" ]; then
    echo '$ curl -sL -o github-api.json https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json'
    curl -sL -o "$SPEC" "https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json"
  fi
  echo "\$ python3 analyze_github_api.py github-api.json   ($(du -h "$SPEC" | cut -f1))"
  python3 -I analyze_github_api.py "$SPEC"
fi
