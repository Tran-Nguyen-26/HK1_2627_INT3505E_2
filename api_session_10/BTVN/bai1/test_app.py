import pytest

import app as app_module


@pytest.fixture
def client():
    app_module._books.clear()
    app_module._next_id = 1
    return app_module.app.test_client()


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json == {"status": "ok"}


def test_version_default_dev(client):
    assert client.get("/version").json == {"git_sha": "dev"}


def test_crud_flow(client):
    r = client.post("/books", json={"title": "Clean Code", "author": "Robert C. Martin"})
    assert r.status_code == 201 and r.json["id"] == 1
    assert client.get("/books/1").json["title"] == "Clean Code"
    assert len(client.get("/books").json) == 1
    assert client.delete("/books/1").status_code == 204
    assert client.get("/books/1").status_code == 404
    assert client.delete("/books/1").status_code == 404


@pytest.mark.parametrize("body", [None, {}, {"title": "x"}, {"title": "", "author": "a"},
                                  {"title": 1, "author": "a"}, {"title": "a" * 129, "author": "a"}])
def test_create_invalid(client, body):
    r = client.post("/books", json=body) if body is not None else client.post("/books", data="nope")
    assert r.status_code == 400
