"""
Thực hành 6.2 — Lộ RED metrics từ Flask bằng prometheus_flask_exporter.

  Rate     : flask_http_request_total                       (counter)
  Errors   : flask_http_request_total{status=~"5.."}        (counter theo status)
  Duration : flask_http_request_duration_seconds_bucket     (histogram, đơn vị GIÂY)

http://host:8000/metrics sẵn sàng cho Prometheus scrape (có bảo vệ bằng Bearer token).
"""
import hmac
import itertools
import os
import random
import time
from functools import wraps

from flask import Flask, abort, jsonify, request
from prometheus_client import Counter
from prometheus_flask_exporter import PrometheusMetrics

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Bảo vệ /metrics: metrics lộ tên endpoint, lưu lượng, version... -> không
# public. Token đọc từ Docker secret (file) hoặc env; không đặt token = mở
# (chỉ dùng khi dev local).
# ---------------------------------------------------------------------------
def _load_metrics_token():
    path = os.environ.get("METRICS_TOKEN_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return os.environ.get("METRICS_TOKEN", "")


METRICS_TOKEN = _load_metrics_token()


def require_metrics_token(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if METRICS_TOKEN:
            auth = request.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, f"Bearer {METRICS_TOKEN}"):
                abort(401)
        return f(*args, **kwargs)

    return wrapper


# ---------------------------------------------------------------------------
# Instrument: 1 dòng PrometheusMetrics(app) là có RED cho mọi endpoint.
#  - group_by="endpoint": nhãn theo TÊN endpoint, không theo URL thô
#    (/orders/1, /orders/2... sẽ nổ cardinality).
#  - buckets: chọn quanh SLO (vd p95 < 300ms) để histogram_quantile chính xác.
# ---------------------------------------------------------------------------
metrics = PrometheusMetrics(
    app,
    group_by="endpoint",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0),
    metrics_decorator=require_metrics_token,
)
metrics.info("flask_api_info", "Thông tin build của service", version="1.0.0")

# Metric nghiệp vụ tự định nghĩa (ngoài RED): số order tạo thành công
ORDERS_CREATED = Counter("orders_created_total", "Số order đã tạo thành công")

# ---------------------------------------------------------------------------
# Giả lập tải thật để dashboard có dữ liệu: độ trễ ngẫu nhiên + tỉ lệ lỗi 5xx.
# Chỉnh qua env khi muốn "bắn" alert (vd SLOW_RATE=0.5 -> p95 vượt 1s).
# ---------------------------------------------------------------------------
ERROR_RATE = float(os.environ.get("ERROR_RATE", "0.02"))   # 2% trả 500
SLOW_RATE = float(os.environ.get("SLOW_RATE", "0.03"))     # 3% chậm 1-2s
BASE_LATENCY = float(os.environ.get("BASE_LATENCY", "0.05"))  # ~50ms trung bình

# Redis lưu bộ đếm order id (cũng là target của job 'redis' trong prometheus.yml)
_redis = None
if os.environ.get("REDIS_URL"):
    import redis

    _redis = redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=1)
_local_ids = itertools.count(1)


def next_order_id():
    return _redis.incr("order:id") if _redis else next(_local_ids)


@app.route("/orders", methods=["POST"])
def create_order():
    if BASE_LATENCY:
        time.sleep(random.expovariate(1 / BASE_LATENCY))
    if random.random() < SLOW_RATE:
        time.sleep(random.uniform(1.0, 2.0))
    if random.random() < ERROR_RATE:
        return jsonify(error="internal error"), 500
    ORDERS_CREATED.inc()
    return jsonify({"id": next_order_id()}), 201


@app.route("/health")
@metrics.do_not_track()  # health check của LB/Prometheus không làm lệch RED
def health():
    return "ok"


@app.errorhandler(401)
def unauthorized(e):
    return jsonify(error="unauthorized"), 401


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
