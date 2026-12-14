"""MVP: API chuyển đổi địa chỉ sau sáp nhập tỉnh (API key, rate limit, analytics)."""
import hashlib
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import Flask, g, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.exceptions import HTTPException

from provinces import PROVINCES, convert

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversions (
    id INTEGER PRIMARY KEY, owner TEXT, input TEXT, old_province TEXT,
    new_province TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, ts TEXT, customer TEXT, endpoint TEXT,
    status INTEGER, latency_ms REAL);
"""


def now(delta=timedelta()):
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%S")


def key_id(key):
    """Không lưu API key thô vào DB, chỉ lưu mã băm rút gọn."""
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def error(status, code, message):
    return jsonify({"error": {"code": code, "message": message}}), status


def create_app(config=None):
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.config.update(
        DATABASE=str(Path(__file__).with_name("data.db")),
        API_KEYS=set(os.getenv("API_KEYS", "demo-key-1,demo-key-2").split(",")),
        ADMIN_KEY=os.getenv("ADMIN_KEY", "admin-key"),
        RATE_LIMIT=os.getenv("RATE_LIMIT", "30 per minute"),
        MAX_CONTENT_LENGTH=10_000,
    )
    app.config.update(config or {})

    def query(sql, args=()):
        with closing(sqlite3.connect(app.config["DATABASE"])) as db, db:
            db.row_factory = sqlite3.Row
            cur = db.execute(sql, args)
            return [dict(r) for r in cur.fetchall()], cur.lastrowid

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.executescript(SCHEMA)

    def caller():
        key = request.headers.get("X-API-Key", "")
        return key_id(key) if key in app.config["API_KEYS"] else None

    # --- Middleware analytics: đăng ký trước limiter để ghi được cả 429 ---
    @app.before_request
    def _start():
        g.t0 = time.perf_counter()

    @app.after_request
    def _record(response):
        if not request.path.startswith("/api/v1/admin"):
            try:
                query("INSERT INTO events (ts, customer, endpoint, status, latency_ms)"
                      " VALUES (?,?,?,?,?)",
                      (now(), caller() or "anon", request.endpoint or "?",
                       response.status_code, (time.perf_counter() - g.t0) * 1000))
            except sqlite3.Error:
                app.logger.exception("không ghi được analytics event")
        return response

    # --- Rate limit theo API key; key sai thì tính theo IP ---
    Limiter(
        key_func=lambda: caller() or get_remote_address(),
        app=app,
        default_limits=[lambda: app.config["RATE_LIMIT"]],
        headers_enabled=True,  # X-RateLimit-Limit / Remaining / Reset
        storage_uri="memory://",
    )

    def require_key(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            g.owner = caller()
            if g.owner is None:
                return error(401, "unauthorized", "thiếu hoặc sai header X-API-Key")
            return view(*args, **kwargs)
        return wrapper

    @app.errorhandler(HTTPException)
    def _http_error(e):
        code = "rate_limited" if e.code == 429 else e.name.lower().replace(" ", "_")
        return error(e.code, code, e.description)

    @app.get("/api/v1/provinces")
    @require_key
    def list_provinces():
        return jsonify({"total": len(PROVINCES), "items": [
            {"name": n, "merged_from": olds} for n, olds in sorted(PROVINCES.items())]})

    @app.post("/api/v1/conversions")
    @require_key
    def create_conversion():
        body = request.get_json(silent=True)
        address = body.get("address") if isinstance(body, dict) else None
        if not isinstance(address, str) or not address.strip() or len(address) > 500:
            return error(400, "invalid_request",
                         "body JSON cần 'address' là chuỗi 1-500 ký tự")
        result = convert(address)
        if result is None:
            return error(422, "province_not_found",
                         "không nhận ra tỉnh/thành ở cuối địa chỉ")
        _, new_id = query(
            "INSERT INTO conversions (owner, input, old_province, new_province,"
            " created_at) VALUES (?,?,?,?,?)",
            (g.owner, address, result["old_province"], result["new_province"], now()))
        return (jsonify({"id": new_id, "input": address, **result}), 201,
                {"Location": f"/api/v1/conversions/{new_id}"})

    fields = "id, input, old_province, new_province, created_at"

    @app.get("/api/v1/conversions")
    @require_key
    def list_conversions():
        limit = min(max(request.args.get("limit", 20, type=int), 1), 100)
        offset = max(request.args.get("offset", 0, type=int), 0)
        items, _ = query(
            f"SELECT {fields} FROM conversions WHERE owner=? ORDER BY id DESC"
            " LIMIT ? OFFSET ?", (g.owner, limit, offset))
        total, _ = query("SELECT COUNT(*) n FROM conversions WHERE owner=?", (g.owner,))
        return jsonify({"items": items, "total": total[0]["n"],
                        "limit": limit, "offset": offset})

    @app.get("/api/v1/conversions/<int:conversion_id>")
    @require_key
    def get_conversion(conversion_id):
        rows, _ = query(f"SELECT {fields} FROM conversions WHERE id=? AND owner=?",
                        (conversion_id, g.owner))
        if not rows:  # của người khác cũng trả 404 để không lộ id
            return error(404, "not_found", "không tìm thấy conversion")
        return jsonify(rows[0])

    @app.get("/api/v1/admin/metrics")
    def metrics():
        if request.headers.get("X-Admin-Key") != app.config["ADMIN_KEY"]:
            return error(401, "unauthorized", "thiếu hoặc sai header X-Admin-Key")
        today, _ = query(
            "SELECT COUNT(*) calls, IFNULL(AVG(latency_ms), 0) latency,"
            " IFNULL(SUM(status >= 400), 0) errors FROM events WHERE ts >= ?",
            (now()[:10],))
        mau, _ = query(
            "SELECT COUNT(DISTINCT customer) n FROM events"
            " WHERE ts >= ? AND customer != 'anon'", (now(timedelta(days=30)),))
        success, _ = query(  # North Star: số địa chỉ chuyển đổi thành công / 7 ngày
            "SELECT COUNT(*) n FROM conversions WHERE created_at >= ?",
            (now(timedelta(days=7)),))
        return jsonify({
            "today_calls": today[0]["calls"],
            "today_errors": today[0]["errors"],
            "avg_latency_ms_today": round(today[0]["latency"], 3),
            "api_mau_30d": mau[0]["n"],
            "successful_conversions_7d": success[0]["n"],
        })

    return app


app = create_app()
