from datetime import timedelta

import pytest
from flask import Flask
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from analytics import ApiEvent, install_analytics, utcnow


@pytest.fixture
def setup(tmp_path):
    app = Flask(__name__)
    app.add_url_rule("/ping", "ping", lambda: "pong")
    app.add_url_rule("/health", "health", lambda: "ok")
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    install_analytics(app, engine)
    return app.test_client(), engine


def metrics(client):
    return client.get("/api/v1/admin/metrics").json


def events(engine):
    with Session(engine) as db:
        return db.scalars(select(ApiEvent)).all()


def test_event_recorded(setup):
    client, engine = setup
    client.get("/ping", headers={"X-Customer-Id": "c1"})
    [e] = events(engine)
    assert (e.customer_id, e.status) == ("c1", 200)
    assert e.latency_ms >= 0


def test_404_recorded(setup):
    client, engine = setup
    client.get("/nope")
    [e] = events(engine)
    assert (e.endpoint, e.status) == ("?", 404)


def test_admin_and_health_skipped(setup):
    client, engine = setup
    client.get("/health")
    metrics(client)
    assert events(engine) == []


def test_mau_distinct_without_anon(setup):
    client, _ = setup
    for cid in ("c1", "c1", "c2"):
        client.get("/ping", headers={"X-Customer-Id": cid})
    client.get("/ping")
    m = metrics(client)
    assert (m["today_calls"], m["api_mau_30d"]) == (4, 2)


def test_time_windows(setup):
    client, engine = setup
    with Session(engine) as db:
        db.add_all([
            ApiEvent(customer_id="recent", ts=utcnow() - timedelta(days=10), latency_ms=1),
            ApiEvent(customer_id="old", ts=utcnow() - timedelta(days=31), latency_ms=1),
        ])
        db.commit()
    m = metrics(client)
    assert (m["today_calls"], m["api_mau_30d"]) == (0, 1)
