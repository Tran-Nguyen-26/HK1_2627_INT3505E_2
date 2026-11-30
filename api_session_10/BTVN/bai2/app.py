"""
BTVN Buổi 10 · Bài 2 — Social Network API (spec BTVN Buổi 6: auth JWT + scope + CRUD posts)
được gia cố 4 lớp bảo vệ:

  Lớp 1  Auth      : JWT HS256 (access/refresh tách typ), scope posts:read / posts:write,
                     chống BOLA (chỉ owner sửa/xoá, post private của người khác -> 404),
                     refresh token thu hồi được (logout), secrets từ environment.
  Lớp 2  Talisman  : ép HTTPS, HSTS, CSP default-src 'none', X-Frame-Options DENY, nosniff,
                     Referrer-Policy, Cache-Control: no-store cho response có dữ liệu cá nhân.
  Lớp 3  Limiter   : login 5/phút theo (IP, email) + 30/phút theo IP, ghi 20/phút theo user,
                     mặc định 100/phút; key = user đã verify JWT, nếu không thì IP.
  Lớp 4  Validate  : pydantic strict + extra="forbid" (chống mass assignment), giới hạn độ dài,
                     kiểu, enum, phân trang; body tối đa 16KB; SQL luôn parameterized.

Endpoints
  POST   /auth/login        {email, password}            -> {access, refresh}
  POST   /auth/refresh      Bearer <refresh>             -> {access}
  POST   /auth/logout       Bearer <refresh>             -> 204 (thu hồi refresh token)
  GET    /posts?limit&offset         scope posts:read    -> post của mình + post public
  POST   /posts             scope posts:write            -> tạo post
  GET    /posts/<id>        scope posts:read
  PATCH  /posts/<id>        scope posts:write, owner
  DELETE /posts/<id>        scope posts:write, owner
  GET    /healthz
"""
import datetime as dt
import os
import sqlite3
import uuid
from contextlib import closing
from functools import wraps
from typing import Literal, Optional

import jwt
from flask import Flask, g, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# =============================================================================
# Cấu hình — secrets lấy từ environment, thiếu thì không khởi động (fail fast)
# =============================================================================
JWT_SECRET = os.environ["JWT_SECRET"]
DB_URL = os.environ["DATABASE_URL"]                      # sqlite:///social.db
if len(JWT_SECRET) < 32:
    raise RuntimeError("JWT_SECRET phải dài >= 32 ký tự")
if not DB_URL.startswith("sqlite:///"):
    raise RuntimeError("DATABASE_URL phải có dạng sqlite:///<file>")
DB_PATH = DB_URL[len("sqlite:///"):]

SEED_PASSWORD = os.environ.get("SEED_PASSWORD", "")      # mật khẩu user demo (chỉ dev)
FORCE_HTTPS = os.environ.get("FORCE_HTTPS", "true").lower() == "true"
RATELIMIT_STORAGE = os.environ.get("RATELIMIT_STORAGE_URI", "redis://redis:6379")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "false").lower() == "true"

ACCESS_TTL = dt.timedelta(minutes=15)
REFRESH_TTL = dt.timedelta(days=7)
JWT_ALG = "HS256"

app = Flask(__name__)
app.config.update(DEBUG=False, PROPAGATE_EXCEPTIONS=False,
                  MAX_CONTENT_LENGTH=16 * 1024)          # body > 16KB -> 413 (API4)
app.json.ensure_ascii = False                            # trả tiếng Việt dạng UTF-8, không \uXXXX
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# =============================================================================
# LỚP 2 — Talisman: HTTPS + security headers
# =============================================================================
Talisman(
    app,
    force_https=FORCE_HTTPS,
    strict_transport_security=True,
    strict_transport_security_max_age=31536000,
    strict_transport_security_include_subdomains=True,
    content_security_policy={"default-src": "'none'", "frame-ancestors": "'none'"},
    frame_options="DENY",
    referrer_policy="no-referrer",
)


@app.after_request
def no_store_sensitive(resp):
    # Token và dữ liệu cá nhân không được cache ở browser/proxy
    if request.path.startswith("/auth/") or request.headers.get("Authorization"):
        resp.cache_control.no_store = True
    return resp


# =============================================================================
# Database (SQLite, luôn dùng placeholder ? — không nối chuỗi)
# =============================================================================
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with closing(db()) as conn, conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                scopes TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL REFERENCES users(id),
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                visibility TEXT NOT NULL CHECK (visibility IN ('public', 'private')),
                created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS revoked_tokens (
                jti TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL);
        """)
        if SEED_PASSWORD and conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            pw = generate_password_hash(SEED_PASSWORD)
            conn.executemany(
                "INSERT INTO users (email, password_hash, scopes) VALUES (?, ?, ?)",
                [("an@vnu.edu.vn", pw, "posts:read posts:write"),
                 ("binh@vnu.edu.vn", pw, "posts:read posts:write"),
                 ("chi@vnu.edu.vn", pw, "posts:read")])        # chỉ đọc


init_db()

# Hash giả để so sánh khi email không tồn tại -> thời gian phản hồi như nhau
_DUMMY_HASH = generate_password_hash("dummy-password-for-timing")


# =============================================================================
# LỚP 4 — Input validation (pydantic)
# =============================================================================
class StrictModel(BaseModel):
    # strict: "123" không được tự ép thành số, 123 không thành chuỗi
    # extra="forbid": gửi thêm owner_id/id/... -> 400 (chống mass assignment, API3)
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


EMAIL_PATTERN = r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$"


class LoginIn(StrictModel):
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=8, max_length=128)


class PostCreate(StrictModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=5000)
    visibility: Literal["public", "private"] = "public"


class PostUpdate(StrictModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    content: Optional[str] = Field(default=None, min_length=1, max_length=5000)
    visibility: Optional[Literal["public", "private"]] = None

    @model_validator(mode="after")
    def at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("cần ít nhất 1 trường: title, content, visibility")
        return self


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")            # query string luôn là chuỗi -> cho ép kiểu
    limit: int = Field(default=20, ge=1, le=50)          # không cho kéo cả bảng (API4)
    offset: int = Field(default=0, ge=0, le=10_000)


class ApiError(Exception):
    def __init__(self, status, error, details=None):
        self.status, self.error, self.details = status, error, details


def parse_json(model):
    if not request.is_json:
        raise ApiError(415, "unsupported_media_type", "Content-Type phải là application/json")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "body phải là JSON object")
    return validate(model, data)


def validate(model, data):
    try:
        return model.model_validate(data)
    except ValidationError as e:
        # Không echo lại input của client (tránh phản chiếu dữ liệu độc / nhạy cảm)
        details = [{"field": ".".join(str(p) for p in err["loc"]) or "body", "msg": err["msg"]}
                   for err in e.errors(include_input=False, include_url=False)]
        raise ApiError(400, "validation_error", details)


# =============================================================================
# LỚP 1 — Auth: JWT access/refresh + scope + revoke
# =============================================================================
def _now():
    return dt.datetime.now(dt.timezone.utc)


def issue_token(user, typ):
    now = _now()
    claims = {"sub": str(user["id"]), "typ": typ, "jti": uuid.uuid4().hex, "iat": now,
              "exp": now + (ACCESS_TTL if typ == "access" else REFRESH_TTL)}
    if typ == "access":
        claims["scope"] = user["scopes"]   # chỉ claim tối thiểu, không đưa email/PII vào JWT
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALG)


def decode_token(token, typ):
    claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG],   # allowlist: chặn alg=none
                        options={"require": ["sub", "exp", "iat", "typ", "jti"]})
    if claims["typ"] != typ:               # refresh token không dùng làm access token và ngược lại
        raise jwt.InvalidTokenError("wrong token type")
    if typ == "refresh":
        with closing(db()) as conn:
            if conn.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (claims["jti"],)).fetchone():
                raise jwt.InvalidTokenError("revoked")
    return claims


def bearer_token():
    auth = request.headers.get("Authorization", "")
    return auth[7:] if auth.startswith("Bearer ") else None


def auth_required(scope=None, typ="access"):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            token = bearer_token()
            if not token:
                raise ApiError(401, "missing_token")
            try:
                claims = decode_token(token, typ)
            except jwt.ExpiredSignatureError:
                raise ApiError(401, "token_expired")
            except jwt.PyJWTError:
                raise ApiError(401, "invalid_token")
            g.claims = claims
            g.user_id = int(claims["sub"])
            if scope and scope not in claims.get("scope", "").split():
                raise ApiError(403, "insufficient_scope", f"cần scope {scope}")
            return f(*args, **kwargs)
        return wrapper
    return deco


# =============================================================================
# LỚP 3 — Rate limiting
# =============================================================================
def client_key():
    # Chỉ dùng user id khi access token đã VERIFY; còn lại theo IP
    token = bearer_token()
    if token:
        try:
            return "u:" + decode_token(token, "access")["sub"]
        except jwt.PyJWTError:
            pass
    return "ip:" + get_remote_address()


limiter = Limiter(
    client_key,
    app=app,
    storage_uri=RATELIMIT_STORAGE,
    default_limits=["100/minute"],
    headers_enabled=True,                  # X-RateLimit-Limit/Remaining/Reset + Retry-After
)
WRITE_LIMIT = "20/minute"


def login_key():
    # Brute-force 1 tài khoản: key theo (IP, email) — kẻ tấn công không khoá được
    # tài khoản của người khác ở IP khác; thêm limit theo IP để chặn dò nhiều email.
    body = request.get_json(silent=True)
    email = body.get("email") if isinstance(body, dict) else None
    email = email.strip().lower()[:254] if isinstance(email, str) else "-"
    return f"login:{get_remote_address()}:{email}"


# =============================================================================
# Error handlers — JSON thống nhất, không lộ stack trace
# =============================================================================
@app.errorhandler(ApiError)
def handle_api_error(e):
    body = {"error": e.error}
    if e.details:
        body["details"] = e.details
    resp = jsonify(body)
    if e.status == 401:
        resp.headers["WWW-Authenticate"] = f'Bearer error="{e.error}"'
    return resp, e.status


@app.errorhandler(429)
def handle_429(e):
    return jsonify(error="rate_limited", details=f"vượt giới hạn {e.description}"), 429


@app.errorhandler(HTTPException)
def handle_http(e):
    return jsonify(error=e.name.lower().replace(" ", "_")), e.code


@app.errorhandler(Exception)
def handle_unexpected(e):
    app.logger.exception("unhandled error")
    return jsonify(error="internal_error"), 500


# =============================================================================
# Endpoints
# =============================================================================
@app.get("/healthz")
@limiter.exempt
def healthz():
    return jsonify(status="ok")


@app.post("/auth/login")
@limiter.limit("5/minute;20/hour", key_func=login_key)            # brute-force 1 tài khoản
@limiter.limit("30/minute", key_func=get_remote_address)          # dò nhiều tài khoản từ 1 IP
def login():
    data = parse_json(LoginIn)
    with closing(db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE email = ?", (data.email.lower(),)).fetchone()
    ok = check_password_hash(user["password_hash"] if user else _DUMMY_HASH, data.password)
    if not user or not ok:
        raise ApiError(401, "invalid_credentials")   # 1 lỗi chung: không lộ email có tồn tại
    return jsonify(access=issue_token(user, "access"), refresh=issue_token(user, "refresh"))


@app.post("/auth/refresh")
@limiter.limit("10/minute", key_func=get_remote_address)
@auth_required(typ="refresh")
def refresh():
    with closing(db()) as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (g.user_id,)).fetchone()
    if not user:
        raise ApiError(401, "invalid_token")
    return jsonify(access=issue_token(user, "access"))


@app.post("/auth/logout")
@limiter.limit("10/minute", key_func=get_remote_address)
@auth_required(typ="refresh")
def logout():
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO revoked_tokens (jti, expires_at) VALUES (?, ?)",
                     (g.claims["jti"], g.claims["exp"]))
    return "", 204


def post_dto(row):
    # DTO: chỉ trả các trường được phép, không trả raw row
    return {"id": row["id"], "owner_id": row["owner_id"], "title": row["title"],
            "content": row["content"], "visibility": row["visibility"], "created_at": row["created_at"]}


def load_visible_post(conn, post_id):
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    # BOLA: post private của người khác trả 404 như không tồn tại (không lộ id hợp lệ)
    if row is None or (row["visibility"] == "private" and row["owner_id"] != g.user_id):
        raise ApiError(404, "not_found")
    return row


def require_owner(row):
    if row["owner_id"] != g.user_id:
        raise ApiError(403, "forbidden", "chỉ chủ bài viết được sửa/xoá")


@app.get("/posts")
@auth_required("posts:read")
def list_posts():
    q = validate(ListQuery, request.args.to_dict())
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT * FROM posts WHERE owner_id = ? OR visibility = 'public' "
            "ORDER BY id LIMIT ? OFFSET ?", (g.user_id, q.limit, q.offset)).fetchall()
    return jsonify(items=[post_dto(r) for r in rows], limit=q.limit, offset=q.offset)


@app.post("/posts")
@limiter.limit(WRITE_LIMIT)
@auth_required("posts:write")
def create_post():
    data = parse_json(PostCreate)
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO posts (owner_id, title, content, visibility, created_at) VALUES (?, ?, ?, ?, ?)",
            (g.user_id, data.title, data.content, data.visibility, _now().isoformat(timespec="seconds")))
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(post_dto(row)), 201


@app.get("/posts/<int:post_id>")
@auth_required("posts:read")
def get_post(post_id):
    with closing(db()) as conn:
        return jsonify(post_dto(load_visible_post(conn, post_id)))


@app.patch("/posts/<int:post_id>")
@limiter.limit(WRITE_LIMIT)
@auth_required("posts:write")
def update_post(post_id):
    data = parse_json(PostUpdate)
    changes = data.model_dump(exclude_unset=True)
    with closing(db()) as conn, conn:
        require_owner(load_visible_post(conn, post_id))
        # Tên cột lấy từ whitelist của model (không từ input), giá trị qua placeholder
        sets = ", ".join(f"{col} = ?" for col in changes)
        conn.execute(f"UPDATE posts SET {sets} WHERE id = ?", (*changes.values(), post_id))
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    return jsonify(post_dto(row))


@app.delete("/posts/<int:post_id>")
@limiter.limit(WRITE_LIMIT)
@auth_required("posts:write")
def delete_post(post_id):
    with closing(db()) as conn, conn:
        require_owner(load_visible_post(conn, post_id))
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    return "", 204


if __name__ == "__main__":
    # FORCE_HTTPS=true: chạy cert tự ký để test bằng `curl -k https://...`
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)),
            ssl_context="adhoc" if FORCE_HTTPS else None)
