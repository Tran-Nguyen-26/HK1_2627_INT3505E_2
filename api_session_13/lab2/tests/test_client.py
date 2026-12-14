from unittest.mock import MagicMock

import pytest

from uetshop_sdk import APIError, UetShopClient, Usage


def response(status, body=None, text=""):
    r = MagicMock(status_code=status, ok=status < 400, text=text)
    if body is None:
        r.json.side_effect = ValueError("not json")
    else:
        r.json.return_value = body
    return r


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr("uetshop_sdk.client.time.sleep", calls.append)
    return calls


def client_with(*responses):
    c = UetShopClient(api_key="sk_test_x")
    c.session.request = MagicMock(side_effect=responses)
    return c


def test_bad_key():
    with pytest.raises(ValueError):
        UetShopClient(api_key="abc")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_retry_then_success(sleeps, status):
    c = client_with(response(status), response(200, {"v": "1"}))
    assert c.pricing() == {"v": "1"}
    assert sleeps == [1]


def test_retry_exhausted(sleeps):
    c = client_with(*[response(503)] * 3)
    with pytest.raises(APIError) as e:
        c.pricing()
    assert (e.value.code, e.value.status) == ("max_retries", 503)
    assert sleeps == [1, 2]


def test_no_retry_on_4xx(sleeps):
    c = client_with(response(402, {"error": {"code": "card_declined", "message": "no"}}))
    with pytest.raises(APIError) as e:
        c.pricing()
    assert (e.value.code, e.value.status) == ("card_declined", 402)
    assert c.session.request.call_count == 1
    assert sleeps == []


def test_non_json_error():
    c = client_with(response(400, text="<p>bad</p>"))
    with pytest.raises(APIError) as e:
        c.pricing()
    assert e.value.code == "http_error"


def test_usage_dataclass():
    c = client_with(response(200, {"cid": "c2", "calls": 5, "cost_usd": 7.5, "v": "1"}))
    assert c.usage("c2") == Usage("c2", 5, 7.5, "1")
