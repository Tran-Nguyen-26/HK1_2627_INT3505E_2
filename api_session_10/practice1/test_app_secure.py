"""
Kiểm thử tự động 4 lớp bảo vệ của app_secure.py.  Chạy: pytest -v
"""
import datetime as dt
import importlib
import os
import sys
import tempfile

import jwt
import pytest

SECRET = "test-secret-0123456789-abcdefghijklmnop"
HTTPS = "https://localhost"


@pytest.fixture(scope="module")
def mod():
    db = os.path.join(tempfile.mkdtemp(), "test.db")
    os.environ.update(
        JWT_SECRET=SECRET,
        DATABASE_URL=f"sqlite:///{db}",
        RATELIMIT_STORAGE_URI="memory://",
        FORCE_HTTPS="true",
    )
    sys.modules.pop("app_secure", None)
    return importlib.import_module("app_secure")


@pytest.fixture
def client(mod):
    mod.limiter.reset()
    return mod.app.test_client()


def token(sub="alice", minutes=15, secret=SECRET, exp=True):
    now = dt.datetime.now(dt.timezone.utc)
    claims = {"sub": sub, "iat": now}
    if exp:
        claims["exp"] = now + dt.timedelta(minutes=minutes)
    return jwt.encode(claims, secret, algorithm="HS256")


def post(client, tok=None, body=None):
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    return client.post("/items", json=body if body is not None else {"name": "book"},
                       headers=headers, base_url=HTTPS)


# ---------- (1) Secrets ----------
def test_missing_secret_fails_fast(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    sys.modules.pop("app_secure", None)
    with pytest.raises(KeyError):
        importlib.import_module("app_secure")
    sys.modules.pop("app_secure", None)


# ---------- (2) HTTPS + headers ----------
def test_http_redirects_to_https(client):
    r = client.post("/items", json={"name": "book"})  # http://
    assert r.status_code in (301, 302)
    assert r.headers["Location"].startswith("https://")


def test_security_headers(client):
    r = post(client, token())
    h = r.headers
    assert "max-age=31536000" in h["Strict-Transport-Security"]
    assert "includeSubDomains" in h["Strict-Transport-Security"]
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert "no-store" in h["Cache-Control"]


# ---------- (4) JWT ----------
def test_missing_token_401(client):
    r = post(client)
    assert r.status_code == 401 and r.json == {"err": "missing token"}


@pytest.mark.parametrize("bad", [
    token(minutes=-1),                 # hết hạn
    token(secret="x" * 40),            # sai chữ ký
    token(exp=False),                  # thiếu exp
    "not.a.jwt",                       # rác
    jwt.encode({"sub": "alice", "exp": 9999999999}, None, algorithm="none"),  # alg=none
])
def test_invalid_token_401(client, bad):
    assert post(client, bad).status_code == 401


def test_valid_token_201_and_saved_to_db(client):
    r1 = post(client, token(), {"name": "book"})
    r2 = post(client, token(), {"name": "pen"})
    assert r1.status_code == 201 and r1.json["name"] == "book"
    assert r2.json["id"] == r1.json["id"] + 1   # id thật từ DB, không phải 42 cố định


# ---------- Input validation ----------
@pytest.mark.parametrize("body", [{}, {"name": ""}, {"name": "   "}, {"name": 123},
                                  {"name": "a" * 65}, ["book"]])
def test_invalid_body_400(client, body):
    assert post(client, token(), body).status_code == 400


def test_sql_injection_is_stored_as_plain_text(client):
    evil = "x'); DROP TABLE items; --"
    assert post(client, token(), {"name": evil}).status_code == 201
    assert post(client, token(), {"name": "still-works"}).status_code == 201


# ---------- (3) Rate limit ----------
def test_rate_limit_429_after_10_per_minute(client):
    t = token("carol")
    codes = [post(client, t).status_code for _ in range(11)]
    assert codes[:10] == [201] * 10
    assert codes[10] == 429
    r = post(client, t)
    assert r.json == {"err": "too many requests"} and "Retry-After" in r.headers


def test_rate_limit_is_per_user(client):
    for _ in range(10):
        post(client, token("dave"))
    assert post(client, token("dave")).status_code == 429
    assert post(client, token("erin")).status_code == 201   # user khác: bucket riêng


def test_rate_limit_applies_before_jwt_check(client):
    # Brute-force token sai vẫn bị chặn theo IP -> 429 thay vì 401 mãi mãi
    codes = [post(client, "forged-token").status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
