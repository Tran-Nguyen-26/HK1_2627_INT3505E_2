"""Kiểm thử thực hành 6.2. Chạy: pytest -v"""
import importlib
import os
import sys

import pytest

TOKEN = "test-metrics-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def load_app(**env):
    base = dict(METRICS_TOKEN=TOKEN, ERROR_RATE="0", SLOW_RATE="0", BASE_LATENCY="0")
    base.update(env)
    os.environ.pop("REDIS_URL", None)
    os.environ.pop("METRICS_TOKEN_FILE", None)
    os.environ.update(base)
    # prometheus_client dùng REGISTRY toàn cục -> dọn collector cũ trước khi import lại
    from prometheus_client import REGISTRY
    for c in list(REGISTRY._collector_to_names):
        REGISTRY.unregister(c)
    sys.modules.pop("app", None)
    return importlib.import_module("app")


@pytest.fixture
def client():
    return load_app().app.test_client()


def metric_text(client):
    r = client.get("/metrics", headers=AUTH)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_orders_and_health(client):
    r = client.post("/orders")
    assert r.status_code == 201 and r.json["id"] == 1
    assert client.post("/orders").json["id"] == 2
    assert client.get("/health").data == b"ok"


def test_metrics_requires_token(client):
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics", headers=AUTH).status_code == 200


def test_red_metrics_exposed(client):
    for _ in range(3):
        client.post("/orders")
    text = metric_text(client)
    # Rate + Errors: counter theo method/status
    assert 'flask_http_request_total{method="POST",status="201"} 3.0' in text
    # Duration: histogram đơn vị giây, bucket tự chọn
    assert 'flask_http_request_duration_seconds_bucket{endpoint="create_order",le="0.3",method="POST",status="201"}' in text
    assert "flask_http_request_duration_seconds_sum" in text
    assert "flask_http_request_duration_seconds_count" in text
    assert "orders_created_total 3.0" in text
    assert 'flask_api_info{version="1.0.0"}' in text


def test_health_not_tracked(client):
    client.get("/health")
    assert 'endpoint="health"' not in metric_text(client)


def test_errors_counted_as_5xx():
    c = load_app(ERROR_RATE="1").app.test_client()
    assert c.post("/orders").status_code == 500
    assert 'flask_http_request_total{method="POST",status="500"} 1.0' in metric_text(c)


def test_token_from_secret_file(tmp_path):
    f = tmp_path / "metrics_token"
    f.write_text("from-file\n")
    os.environ["METRICS_TOKEN_FILE"] = str(f)
    os.environ["METRICS_TOKEN"] = ""
    from prometheus_client import REGISTRY
    for col in list(REGISTRY._collector_to_names):
        REGISTRY.unregister(col)
    sys.modules.pop("app", None)
    c = importlib.import_module("app").app.test_client()
    os.environ.pop("METRICS_TOKEN_FILE")
    assert c.get("/metrics", headers={"Authorization": "Bearer from-file"}).status_code == 200
    assert c.get("/metrics").status_code == 401
