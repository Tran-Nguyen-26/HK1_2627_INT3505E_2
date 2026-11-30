"""Kiểm thử 4 lớp bảo vệ của Bài 2. Chạy: pytest -v"""
import datetime as dt
import importlib
import os
import sys
import tempfile
from contextlib import closing

import jwt
import pytest

SECRET = "test-secret-0123456789-abcdefghijklmnop"
PASSWORD = "demo-pass-123"
HTTPS = "https://localhost"


@pytest.fixture(scope="module")
def mod():
    os.environ.update(
        JWT_SECRET=SECRET,
        DATABASE_URL=f"sqlite:///{os.path.join(tempfile.mkdtemp(), 't.db')}",
        SEED_PASSWORD=PASSWORD, RATELIMIT_STORAGE_URI="memory://", FORCE_HTTPS="true")
    sys.modules.pop("app", None)
    return importlib.import_module("app")


@pytest.fixture
def client(mod):
    mod.limiter.reset()
    with closing(mod.db()) as conn, conn:
        conn.execute("DELETE FROM posts")
        conn.execute("DELETE FROM revoked_tokens")
    return mod.app.test_client()


def call(client, method, path, token=None, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.open(path, method=method, headers=headers, base_url=HTTPS, **kw)


def login(client, email="an@vnu.edu.vn", password=PASSWORD):
    return call(client, "POST", "/auth/login", json={"email": email, "password": password})


def tokens(client, email="an@vnu.edu.vn"):
    r = login(client, email)
    assert r.status_code == 200, r.json
    return r.json


def new_post(client, token, **body):
    data = {"title": "Hello", "content": "World", **body}
    return call(client, "POST", "/posts", token, json=data)


# ---------------- Lớp 1: Auth ----------------
def test_login_success_and_generic_error(client):
    assert set(tokens(client)) == {"access", "refresh"}
    wrong_pw = login(client, password="wrong-password")
    no_user = login(client, email="ghost@vnu.edu.vn")
    assert wrong_pw.status_code == no_user.status_code == 401
    assert wrong_pw.json == no_user.json == {"error": "invalid_credentials"}


def test_protected_requires_valid_token(client, mod):
    assert call(client, "GET", "/posts").json["error"] == "missing_token"
    expired = jwt.encode({"sub": "1", "typ": "access", "jti": "x", "scope": "posts:read",
                          "iat": dt.datetime(2020, 1, 1), "exp": dt.datetime(2020, 1, 2)}, SECRET)
    assert call(client, "GET", "/posts", expired).json["error"] == "token_expired"
    forged = jwt.encode({"sub": "1", "typ": "access", "jti": "x", "scope": "posts:read",
                         "iat": dt.datetime.now(dt.timezone.utc),
                         "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)}, "x" * 40)
    assert call(client, "GET", "/posts", forged).status_code == 401
    none_alg = jwt.encode({"sub": "1", "typ": "access"}, None, algorithm="none")
    assert call(client, "GET", "/posts", none_alg).status_code == 401


def test_refresh_token_cannot_be_used_as_access(client):
    t = tokens(client)
    assert call(client, "GET", "/posts", t["refresh"]).status_code == 401
    assert call(client, "POST", "/auth/refresh", t["access"]).status_code == 401


def test_refresh_and_logout_revokes(client):
    t = tokens(client)
    r = call(client, "POST", "/auth/refresh", t["refresh"])
    assert r.status_code == 200 and call(client, "GET", "/posts", r.json["access"]).status_code == 200
    assert call(client, "POST", "/auth/logout", t["refresh"]).status_code == 204
    assert call(client, "POST", "/auth/refresh", t["refresh"]).status_code == 401


def test_insufficient_scope(client):
    chi = tokens(client, "chi@vnu.edu.vn")["access"]     # chỉ có posts:read
    assert call(client, "GET", "/posts", chi).status_code == 200
    r = new_post(client, chi)
    assert r.status_code == 403 and r.json["error"] == "insufficient_scope"


def test_crud_and_bola(client):
    an = tokens(client)["access"]
    binh = tokens(client, "binh@vnu.edu.vn")["access"]
    pub = new_post(client, an).json
    priv = new_post(client, an, visibility="private").json
    # owner: đọc/sửa/xoá được
    assert call(client, "GET", f"/posts/{priv['id']}", an).status_code == 200
    r = call(client, "PATCH", f"/posts/{pub['id']}", an, json={"title": "Edited"})
    assert r.status_code == 200 and r.json["title"] == "Edited"
    # user khác: post private như không tồn tại, post public đọc được nhưng không sửa/xoá được
    assert call(client, "GET", f"/posts/{priv['id']}", binh).status_code == 404
    assert call(client, "GET", f"/posts/{pub['id']}", binh).status_code == 200
    assert call(client, "PATCH", f"/posts/{pub['id']}", binh, json={"title": "hack"}).status_code == 403
    assert call(client, "DELETE", f"/posts/{pub['id']}", binh).status_code == 403
    assert [p["id"] for p in call(client, "GET", "/posts", binh).json["items"]] == [pub["id"]]
    assert call(client, "DELETE", f"/posts/{pub['id']}", an).status_code == 204
    assert call(client, "GET", f"/posts/{pub['id']}", an).status_code == 404


# ---------------- Lớp 2: Talisman ----------------
def test_http_redirects_to_https(client):
    r = client.post("/auth/login", json={})
    assert r.status_code in (301, 302) and r.headers["Location"].startswith("https://")


def test_security_headers(client):
    h = login(client).headers
    assert "max-age=31536000" in h["Strict-Transport-Security"]
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert h["X-Frame-Options"] == "DENY"
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Referrer-Policy"] == "no-referrer"
    assert "no-store" in h["Cache-Control"]


# ---------------- Lớp 3: Rate limit ----------------
def test_login_bruteforce_limited(client):
    codes = [login(client, password="wrong-password").status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    r = login(client)                                   # đúng mật khẩu cũng bị chặn
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_write_limit_per_user(client):
    an = tokens(client)["access"]
    binh = tokens(client, "binh@vnu.edu.vn")["access"]
    codes = [new_post(client, an).status_code for _ in range(21)]
    assert codes[:20] == [201] * 20 and codes[20] == 429
    assert new_post(client, binh).status_code == 201    # user khác có bucket riêng


# ---------------- Lớp 4: Validation ----------------
@pytest.mark.parametrize("body", [
    {"title": "", "content": "x"},
    {"title": "a" * 121, "content": "x"},
    {"title": 123, "content": "x"},
    {"title": "t", "content": "x", "visibility": "friends"},
    {"title": "t"},
    {"title": "t", "content": "x", "owner_id": 2},        # mass assignment
])
def test_create_post_invalid(client, body):
    r = call(client, "POST", "/posts", tokens(client)["access"], json=body)
    assert r.status_code == 400 and r.json["error"] == "validation_error"


def test_validation_misc(client):
    an = tokens(client)["access"]
    assert login(client, email="not-an-email").status_code == 400
    assert call(client, "POST", "/posts", an, data="title=x").status_code == 415
    assert call(client, "POST", "/posts", an, data="[1]", content_type="application/json").status_code == 400
    assert call(client, "GET", "/posts?limit=1000", an).status_code == 400
    assert call(client, "GET", "/posts?limit=abc", an).status_code == 400
    assert call(client, "PATCH", "/posts/1", an, json={}).status_code == 400
    big = {"title": "t", "content": "x" * 20000}
    assert call(client, "POST", "/posts", an, json=big).status_code == 413


def test_sql_injection_stored_as_text(client):
    an = tokens(client)["access"]
    evil = "x'); DROP TABLE posts; --"
    assert new_post(client, an, title=evil).json["title"] == evil
    assert call(client, "GET", "/posts", an).status_code == 200
