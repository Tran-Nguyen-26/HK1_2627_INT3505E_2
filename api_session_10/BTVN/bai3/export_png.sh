#!/usr/bin/env bash
# Xuất PNG dashboard "Books API · RED" qua Grafana Image Renderer.
# Dùng: ./export_png.sh [khoảng_thời_gian=15m]   -> screenshots/*.png
set -eu
cd "$(dirname "$0")"
set -a; source .env; set +a
RANGE="${1:-15m}"
GRAFANA="http://localhost:3001"
AUTH="admin:${GRAFANA_ADMIN_PASSWORD}"
UID_="books-api-red"
Q="orgId=1&from=now-${RANGE}&to=now&tz=Asia%2FHo_Chi_Minh"
mkdir -p screenshots

render() {  # render <url> <file>
  curl -sf -u "$AUTH" --max-time 120 "$1" -o "$2" && echo "  $2 ($(du -h "$2" | cut -f1))"
}

echo "Xuất PNG (from=now-${RANGE})..."
render "$GRAFANA/render/d/$UID_/books-api-red?$Q&width=1600&height=1000&kiosk=true" screenshots/dashboard.png
for id in 1 2 3 4; do
  render "$GRAFANA/render/d-solo/$UID_/books-api-red?$Q&panelId=$id&width=1000&height=500" "screenshots/panel-$id.png"
done
