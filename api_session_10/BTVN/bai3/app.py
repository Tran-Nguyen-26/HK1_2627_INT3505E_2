"""
BTVN Buổi 10 · Bài 3 — Books API được instrument bằng prometheus_flask_exporter.

Metrics RED tự sinh (scrape tại /metrics, bảo vệ bằng Bearer token):
  flask_http_request_duration_seconds_{bucket,sum,count}{method,status,endpoint}   Duration + Rate
  flask_http_request_total{method,status}                                          Rate + Errors
  books_created_total                                                              metric nghiệp vụ

Giả lập tải thật qua env: BASE_LATENCY (giây), SLOW_RATE, ERROR_RATE.
"""
import hmac
import os
import random
import threading
import time
from functools import wraps

from flask import Flask, abort, jsonify, request
from prometheus_client import Counter, Gauge
from prometheus_flask_exporter import PrometheusMetrics

app = Flask(__name__)
app.json.ensure_ascii = False


# ------------------------------ bảo vệ /metrics ------------------------------
def _metrics_token():
    path = os.environ.get("METRICS_TOKEN_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return os.environ.get("METRICS_TOKEN", "")


METRICS_TOKEN = _metrics_token()


def require_metrics_token(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if METRICS_TOKEN and not hmac.compare_digest(
                request.headers.get("Authorization", ""), f"Bearer {METRICS_TOKEN}"):
            abort(401)
        return f(*args, **kwargs)
    return wrapper


# ------------------------------ instrument -----------------------------------
metrics = PrometheusMetrics(
    app,
    group_by="endpoint",                                       # nhãn theo tên route, tránh cardinality cao
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0),   # quanh SLO p95 < 300ms
    metrics_decorator=require_metrics_token,
    excluded_paths=["^/metrics$"],                             # request scrape không tính vào RED
)
metrics.info("books_api_info", "Build info", version="1.0.0")
BOOKS_CREATED = Counter("books_created_total", "Số sách đã tạo")
BOOKS_STORED = Gauge("books_stored", "Số sách đang lưu")

# ------------------------------ giả lập tải ----------------------------------
BASE_LATENCY = float(os.environ.get("BASE_LATENCY", "0.04"))
SLOW_RATE = float(os.environ.get("SLOW_RATE", "0.02"))
ERROR_RATE = float(os.environ.get("ERROR_RATE", "0.01"))


def simulate():
    if BASE_LATENCY:
        time.sleep(random.expovariate(1 / BASE_LATENCY))
    if random.random() < SLOW_RATE:
        time.sleep(random.uniform(0.6, 1.5))
    if random.random() < ERROR_RATE:
        abort(500)


# ------------------------------ Books API ------------------------------------
_books, _lock = {}, threading.Lock()
_next_id = 1


@app.get("/books")
def list_books():
    simulate()
    return jsonify(list(_books.values())[-50:])


@app.post("/books")
def create_book():
    global _next_id
    simulate()
    body = request.get_json(silent=True)
    title = body.get("title") if isinstance(body, dict) else None
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 128:
        return jsonify(error="title phải là chuỗi 1-128 ký tự"), 400
    with _lock:
        book = {"id": _next_id, "title": title.strip()}
        _books[_next_id] = book
        _next_id += 1
        BOOKS_STORED.set(len(_books))
    BOOKS_CREATED.inc()
    return jsonify(book), 201


@app.get("/books/<int:book_id>")
def get_book(book_id):
    simulate()
    book = _books.get(book_id)
    return (jsonify(book), 200) if book else (jsonify(error="not found"), 404)


@app.delete("/books/<int:book_id>")
def delete_book(book_id):
    simulate()
    with _lock:
        if _books.pop(book_id, None) is None:
            return jsonify(error="not found"), 404
        BOOKS_STORED.set(len(_books))
    return "", 204


@app.get("/healthz")
@metrics.do_not_track()
def healthz():
    return jsonify(status="ok")


@app.errorhandler(401)
def unauthorized(e):
    return jsonify(error="unauthorized"), 401


@app.errorhandler(500)
def internal(e):
    return jsonify(error="internal error"), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
