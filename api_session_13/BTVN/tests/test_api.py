import sqlite3

import pytest

from app import create_app
from provinces import PROVINCES, convert

KEY = {"X-API-Key": "demo-key-1"}
OTHER = {"X-API-Key": "demo-key-2"}
ADDRESS = {"address": "Phường Liên Bảo, TP Vĩnh Yên, tỉnh Vĩnh Phúc"}


def make(tmp_path, limit="100 per minute"):
    app = create_app({"DATABASE": str(tmp_path / "t.db"), "RATE_LIMIT": limit,
                      "API_KEYS": {"demo-key-1", "demo-key-2"}, "ADMIN_KEY": "admin"})
    return app.test_client()


@pytest.fixture
def client(tmp_path):
    return make(tmp_path)


def test_63_old_to_34_new():
    assert len(PROVINCES) == 34
    olds = [o for group in PROVINCES.values() for o in group]
    assert len(olds) == len(set(olds)) == 63
    assert all(convert(o)["old_province"] == o for o in olds)


@pytest.mark.parametrize("text,new", [
    ("12 Lê Lợi, binh duong", "Hồ Chí Minh"),
    ("Q.1, TP.HCM, Việt Nam", "Hồ Chí Minh"),
    ("Thành phố Huế", "Huế"),
])
def test_input_variants(text, new):
    assert convert(text)["new_province"] == new


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_auth_fail(client, headers):
    r = client.get("/api/v1/conversions", headers=headers)
    assert r.status_code == 401
    assert r.json["error"]["code"] == "unauthorized"


def test_create_success(client):
    r = client.post("/api/v1/conversions", json=ADDRESS, headers=KEY)
    assert r.status_code == 201
    assert r.json["new_province"] == "Phú Thọ" and r.json["changed"] is True
    assert r.headers["Location"] == f"/api/v1/conversions/{r.json['id']}"


def test_get_by_id_and_list(client):
    new_id = client.post("/api/v1/conversions", json=ADDRESS, headers=KEY).json["id"]
    assert client.get(f"/api/v1/conversions/{new_id}", headers=KEY).status_code == 200
    assert client.get("/api/v1/conversions", headers=KEY).json["total"] == 1


def test_other_customer_cannot_read(client):
    new_id = client.post("/api/v1/conversions", json=ADDRESS, headers=KEY).json["id"]
    assert client.get(f"/api/v1/conversions/{new_id}", headers=OTHER).status_code == 404
    assert client.get("/api/v1/conversions", headers=OTHER).json["total"] == 0


@pytest.mark.parametrize("body,status", [
    ({}, 400), ({"address": 5}, 400), (["x"], 400), ({"address": "Sao Hỏa"}, 422),
])
def test_bad_input(client, body, status):
    r = client.post("/api/v1/conversions", json=body, headers=KEY)
    assert r.status_code == status
    assert "code" in r.json["error"]


def test_rate_limit(tmp_path):
    client = make(tmp_path, limit="2 per minute")
    first = client.get("/api/v1/provinces", headers=KEY)
    assert first.headers["X-RateLimit-Remaining"] == "1"
    client.get("/api/v1/provinces", headers=KEY)
    r = client.get("/api/v1/provinces", headers=KEY)
    assert r.status_code == 429
    assert r.headers["X-RateLimit-Remaining"] == "0"
    assert r.json["error"]["code"] == "rate_limited"
    assert client.get("/api/v1/provinces", headers=OTHER).status_code == 200


def test_metrics(client, tmp_path):
    client.post("/api/v1/conversions", json=ADDRESS, headers=KEY)
    client.get("/api/v1/conversions")  # 401, ẩn danh
    assert client.get("/api/v1/admin/metrics").status_code == 401
    m = client.get("/api/v1/admin/metrics", headers={"X-Admin-Key": "admin"}).json
    assert (m["today_calls"], m["today_errors"], m["api_mau_30d"],
            m["successful_conversions_7d"]) == (2, 1, 1, 1)
    with sqlite3.connect(tmp_path / "t.db") as db:  # không lưu key thô
        assert "demo-key-1" not in str(db.execute("SELECT * FROM events").fetchall())
