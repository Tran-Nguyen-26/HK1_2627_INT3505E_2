import pytest

from app import app


@pytest.fixture
def client():
    return app.test_client()


def test_pricing_200(client):
    assert client.get("/api/v1/pricing").status_code == 200


def test_version_match(client):
    r = client.get("/api/v1/pricing")
    assert r.headers["X-Pricing-Version"] == "2026-08-31"


def test_free_zero(client):
    assert client.get("/api/v1/usage/c1?tier=free").json["cost_usd"] == 0.0
