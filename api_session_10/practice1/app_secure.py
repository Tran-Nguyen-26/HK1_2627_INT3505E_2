"""
app_secure.py — Bài tập 5.4: thêm 4 lớp bảo vệ vào Flask API (từ app_v0.py).

    PHẦN 1/2: setup + (1) secrets + (2) HTTPS / security headers
    PHẦN 2/2: (3) rate-limit + (4) JWT + endpoint hoàn chỉnh

Thứ tự decorator: @app.post -> @limiter.limit -> @jwt_required -> handler
  => rate-limit chạy TRƯỚC khi kiểm tra JWT, nên kẻ tấn công brute-force token
     cũng bị chặn 429 (theo IP), không chỉ người dùng hợp lệ.
"""

# =====================================================================
# PHẦN 1/2 — setup + secrets + headers
# =====================================================================

# (1) Secrets từ environment ------------------------------------------
import os
import sqlite3
from contextlib import closing
from functools import wraps

import jwt
from flask import Flask, g, jsonify, request
from flask_talisman import Talisman
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)

# Không hard-code: thiếu biến môi trường -> KeyError, app không khởi động
# (fail fast thay vì âm thầm chạy với secret mặc định — OWASP API8).
JWT_SECRET = os.environ["JWT_SECRET"]
DB_URL = os.environ["DATABASE_URL"]  # vd: sqlite:///items.db

if len(JWT_SECRET) < 32:
    raise RuntimeError("JWT_SECRET phải dài >= 32 ký tự (HS256 cần key đủ mạnh)")

# Tuỳ chọn cấu hình qua env (giá trị mặc định = an toàn cho production)
FORCE_HTTPS = os.environ.get("FORCE_HTTPS", "true").lower() == "true"
RATELIMIT_STORAGE = os.environ.get("RATELIMIT_STORAGE_URI", "redis://redis:6379")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "false").lower() == "true"

# Sau reverse proxy (nginx/LB): lấy đúng IP client + scheme https từ
# X-Forwarded-For / X-Forwarded-Proto. Chỉ bật khi thực sự có proxy phía trước,
# nếu không client có thể giả mạo header để né rate-limit.
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# (2) HTTPS / security headers -----------------------------------------
Talisman(
    app,
    force_https=FORCE_HTTPS,                 # http -> 302 sang https
    strict_transport_security=True,          # Strict-Transport-Security
    strict_transport_security_max_age=31536000,
    strict_transport_security_include_subdomains=True,
    content_security_policy={"default-src": "'none'"},  # Content-Security-Policy
    frame_options="DENY",                    # X-Frame-Options: DENY
    # X-Content-Type-Options: nosniff được Talisman bật mặc định
)
app.config["DEBUG"] = False                  # không lộ stack trace / debugger
app.config["PROPAGATE_EXCEPTIONS"] = False


@app.after_request
def protect_sensitive(resp):
    # Response của request có token (dữ liệu cá nhân) không được cache
    # ở browser/proxy.
    if request.headers.get("Authorization"):
        resp.cache_control.no_store = True
    # Giảm fingerprint (Werkzeug dev server vẫn tự thêm Server; production
    # dùng gunicorn/nginx với server_tokens off).
    resp.headers.pop("X-Powered-By", None)
    return resp


# =====================================================================
# PHẦN 2/2 — rate-limit + JWT + endpoint
# =====================================================================

# (3) Rate-limit: user đã verify hoặc IP ---------------------------------
from flask_limiter import Limiter  # noqa: E402
from flask_limiter.util import get_remote_address  # noqa: E402


def _decode_token(token):
    """Verify chữ ký + exp; bắt buộc có claim sub và exp."""
    return jwt.decode(
        token,
        JWT_SECRET,
        algorithms=["HS256"],                # chặn tấn công alg=none / đổi thuật toán
        options={"require": ["sub", "exp"]},
    )


def client_key():
    # Chỉ dùng user_id khi JWT đã VERIFY thành công; token giả/hết hạn
    # -> rơi về key theo IP.
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        try:
            claims = _decode_token(auth[7:])
            return "u:" + str(claims["sub"])
        except (jwt.PyJWTError, KeyError):
            pass
    return "ip:" + get_remote_address()


limiter = Limiter(
    client_key,
    app=app,
    storage_uri=RATELIMIT_STORAGE,           # Redis khi chạy nhiều instance
    default_limits=["200/hour", "50/minute"],
    headers_enabled=True,                    # X-RateLimit-* và Retry-After
)


@app.errorhandler(429)
def too_many(e):
    return jsonify(err="too many requests"), 429


# (4) Decorator: reject invalid JWT ------------------------------------
def jwt_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        # Lưu ý: KHÔNG đặt tên biến header là `a` như trên slide vì sẽ đè lên
        # *a (positional args) -> f(*a) bị gọi với từng ký tự của header.
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return jsonify(err="missing token"), 401
        try:
            g.user = _decode_token(auth[7:])
        except jwt.ExpiredSignatureError:
            return jsonify(err="token expired"), 401
        except jwt.PyJWTError:
            return jsonify(err="invalid token"), 401
        return f(*args, **kwargs)

    return wrapper


# --- DB thật (thay cho id giả lập 42) — parameterized query (5.3) -------
def _db_path():
    prefix = "sqlite:///"
    if not DB_URL.startswith(prefix):
        raise RuntimeError("Bài thực hành chỉ hỗ trợ DATABASE_URL dạng sqlite:///<file>")
    return DB_URL[len(prefix):]


def init_db():
    with closing(sqlite3.connect(_db_path())) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS items ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " name TEXT NOT NULL,"
            " owner TEXT NOT NULL)"
        )


def insert_item(name, owner):
    with closing(sqlite3.connect(_db_path())) as conn, conn:
        # Placeholder ? — KHÔNG nối chuỗi input vào SQL
        cur = conn.execute("INSERT INTO items (name, owner) VALUES (?, ?)", (name, owner))
        return cur.lastrowid


init_db()


# --- Endpoint -----------------------------------------------------------
@app.post("/items")
@limiter.limit("10/minute")
@jwt_required
def create_item():
    body = request.get_json(silent=True)
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
        return {"err": "invalid name"}, 400
    name = name.strip()
    item_id = insert_item(name, str(g.user["sub"]))
    return {"id": item_id, "name": name}, 201


@app.errorhandler(500)
def internal_error(e):
    # Không leak stack trace / thông tin nội bộ ra client
    return jsonify(err="internal server error"), 500


if __name__ == "__main__":
    # Local: FORCE_HTTPS=true thì chạy kèm cert tự ký (ssl_context="adhoc",
    # cần gói cryptography) để test được bằng `curl -k https://...`.
    ssl = "adhoc" if FORCE_HTTPS else None
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), ssl_context=ssl)
