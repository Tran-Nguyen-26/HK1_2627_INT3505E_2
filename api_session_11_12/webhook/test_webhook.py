"""Kiểm thử webhook gateway ↔ merchant. Chạy: pytest -v"""
import hashlib
import hmac
import importlib
import json
import os
import sys
import tempfile
import time
import types

import pytest
import requests

SECRET = "whsec_test_secret_0123456789abcdef"


class Env:
    """Nạp gateway + merchant với DB tạm; gateway gửi thẳng vào merchant (không qua mạng)."""

    def __init__(self, monkeypatch):
        tmp = tempfile.mkdtemp()
        os.environ.update(GATEWAY_DB=f"{tmp}/g.db", MERCHANT_DB=f"{tmp}/m.db", WEBHOOK_SECRET=SECRET,
                          ENABLE_CHAOS="true", WEBHOOK_BASE_DELAY="0", WEBHOOK_MAX_ATTEMPTS="4")
        for name in ("gateway", "merchant"):
            sys.modules.pop(name, None)
        self.gw = importlib.import_module("gateway")
        self.mc = importlib.import_module("merchant")
        self.gw_client = self.gw.app.test_client()
        self.mc_client = self.mc.app.test_client()
        self.sent = []                                   # headers của mọi lần gửi
        self.network_errors = 0                          # số lần giả lập lỗi mạng trước khi thông
        monkeypatch.setattr(self.gw, "ALLOW_PRIVATE_URLS", True)
        monkeypatch.setattr(self.gw, "MAX_DELAY", 0.01)  # test không phải ngủ theo Retry-After
        monkeypatch.setattr(self.gw.requests, "post", self._post)
        ep = self.gw_client.post("/webhook-endpoints", json={"url": "http://merchant.test/webhooks/payments",
                                                              "secret": SECRET})
        assert ep.status_code == 201

    def _post(self, url, data=None, headers=None, timeout=None, allow_redirects=None):
        self.sent.append(dict(headers))
        if self.network_errors > 0:
            self.network_errors -= 1
            raise requests.ConnectionError("simulated")
        r = self.mc_client.post("/webhooks/payments", data=data, headers=headers)
        return types.SimpleNamespace(status_code=r.status_code, headers=r.headers)

    def chaos(self, mode, fail_first=1):
        assert self.mc_client.post("/admin/chaos", json={"mode": mode, "fail_first": fail_first}).status_code == 200

    def payment(self, amount=120000, **kw):
        r = self.gw_client.post("/payments", json={"amount": amount, "currency": "VND"}, **kw)
        assert r.status_code == 201
        return r.json["id"]

    def act(self, pid, action):
        r = self.gw_client.post(f"/payments/{pid}:{action}")
        assert r.status_code == 200, r.json
        return r.json

    def events(self, pid=None):
        items = self.gw_client.get("/events").json["items"]
        return [e for e in reversed(items) if pid is None or e["payment_id"] == pid]

    def settle(self, event_id, rounds=200):
        for _ in range(rounds):
            self.gw.process_due_events()
            ev = self.gw_client.get(f"/events/{event_id}").json
            if ev["status"] != "pending":
                return ev
            time.sleep(0.005)
        raise AssertionError("event vẫn pending")

    def stats(self):
        return self.mc_client.get("/stats").json


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


def signed(body: dict, event_id=None, ts=None, secret=SECRET):
    raw = json.dumps(body).encode()
    eid = event_id or body["id"]
    ts = str(ts if ts is not None else int(time.time()))
    sig = hmac.new(secret.encode(), f"{eid}.{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return raw, {"Webhook-Id": eid, "Webhook-Timestamp": ts, "Webhook-Signature": f"v1={sig}",
                 "Content-Type": "application/json"}


def event(eid="evt_1", etype="payment.paid", seq=2, pid="pay_1", amount=100, status="paid"):
    return {"id": eid, "type": etype, "sequence": seq,
            "data": {"payment": {"id": pid, "amount": amount, "currency": "VND", "status": status}}}


# ============================================================ (a) payload & thiết kế sự kiện
def test_payload_shape_and_event_id_per_event(env):
    pid = env.payment()
    env.act(pid, "pay")
    ev = env.gw_client.get(f"/events/{env.events(pid)[0]['id']}").json
    p = ev["payload"]
    assert p["type"] == "payment.paid" and p["id"] == ev["id"] and p["sequence"] == 2
    assert p["data"]["payment"] == {"id": pid, "amount": 120000, "currency": "VND", "status": "paid"}
    assert "api_version" in p and "created" in p


def test_each_transition_emits_one_event_with_increasing_sequence(env):
    pid = env.payment()
    env.act(pid, "pay")
    env.act(pid, "refund")
    evs = [env.gw_client.get(f"/events/{e['id']}").json["payload"] for e in env.events(pid)]
    assert [(e["type"], e["sequence"]) for e in evs] == [("payment.paid", 2), ("payment.refunded", 3)]
    assert len({e["id"] for e in evs}) == 2


def test_invalid_transitions_rejected(env):
    pid = env.payment()
    assert env.gw_client.post(f"/payments/{pid}:refund").status_code == 409     # chưa paid
    env.act(pid, "pay")
    assert env.gw_client.post(f"/payments/{pid}:pay").status_code == 409        # paid rồi
    assert env.gw_client.post(f"/payments/{pid}:explode").status_code == 404
    assert len(env.events(pid)) == 1                                           # lỗi không phát thêm event


# ============================================================ idempotency key (slide 30)
def test_idempotency_key_returns_same_payment(env):
    h = {"Idempotency-Key": "pay_8f2a"}
    a = env.gw_client.post("/payments", json={"amount": 5000, "currency": "VND"}, headers=h)
    b = env.gw_client.post("/payments", json={"amount": 5000, "currency": "VND"}, headers=h)
    assert a.status_code == b.status_code == 201 and a.json["id"] == b.json["id"]
    assert b.headers["Idempotent-Replayed"] == "true"
    c = env.gw_client.post("/payments", json={"amount": 9999, "currency": "VND"}, headers=h)
    assert c.status_code == 422                                                 # cùng key, khác payload
    d = env.gw_client.post("/payments", json={"amount": 5000, "currency": "VND"})
    assert d.json["id"] != a.json["id"]                                         # không key -> payment mới


# ============================================================ retry / backoff (slide 31)
class FixedRng:
    def uniform(self, a, b):
        return 1.0


def test_backoff_exponential_with_cap_and_retry_after(env, monkeypatch):
    gw = env.gw
    monkeypatch.setattr(gw, "BASE_DELAY", 1.0)
    monkeypatch.setattr(gw, "MAX_DELAY", 60.0)
    assert [gw.backoff_delay(n, rng=FixedRng()) for n in (1, 2, 3, 4)] == [1, 2, 4, 8]
    assert gw.backoff_delay(10, rng=FixedRng()) == 60                           # trần
    assert gw.backoff_delay(1, retry_after=30, rng=FixedRng()) == 30            # tôn trọng Retry-After
    assert gw.backoff_delay(3, retry_after=1, rng=FixedRng()) == 4              # Retry-After nhỏ hơn -> giữ backoff
    for _ in range(200):                                                        # jitter ±20%
        assert 3.2 <= gw.backoff_delay(3) <= 4.8


@pytest.mark.parametrize("status,error,expected", [
    (200, None, False), (400, None, False), (401, None, False), (403, None, False), (404, None, False),
    (301, None, False), (408, None, True), (429, None, True), (500, None, True), (502, None, True),
    (503, None, True), (504, None, True), (None, "ConnectionError", True), (None, "Timeout", True),
    (None, "blocked_url: x", False)])
def test_retryable_classification(env, status, error, expected):
    assert env.gw.is_retryable(status, error) is expected


def test_retry_after_parsing(env):
    assert env.gw.parse_retry_after("7") == 7.0
    assert env.gw.parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert env.gw.parse_retry_after(None) is None


# ============================================================ demo: happy path
def test_happy_path_delivers_once_with_signature(env):
    pid = env.payment(amount=120000)
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert ev["status"] == "delivered" and [a["http_status"] for a in ev["attempts"]] == [200]
    s = env.stats()
    assert s["revenue"] == 120000 and s["processed_events"] == 1
    h = env.sent[0]
    assert h["Webhook-Id"] == ev["id"] and h["Webhook-Signature"].startswith("v1=")


# ============================================================ demo: receiver trả 500 lần đầu
def test_receiver_500_then_retry_same_event_id_processed_once(env):
    env.chaos("before", fail_first=1)
    pid = env.payment(amount=120000)
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert [a["http_status"] for a in ev["attempts"]] == [500, 200]
    assert ev["attempts"][0]["outcome"] == "will_retry" and ev["attempts"][1]["outcome"] == "delivered"
    assert len({h["Webhook-Id"] for h in env.sent}) == 1                        # cùng event id ở mọi lần gửi
    assert env.sent[0]["Webhook-Signature"] != "" and [h["Webhook-Attempt"] for h in env.sent] == ["1", "2"]
    s = env.stats()
    assert s["revenue"] == 120000 and s["processed_events"] == 1
    assert s["naive_revenue"] == 120000                  # lỗi xảy ra TRƯỚC khi xử lý nên chưa có gì bị cộng
    assert s["deliveries_received"] == {ev["id"]: 2}


# ============================================================ nhận trùng: đã xử lý nhưng mất ack
def test_lost_ack_duplicate_not_double_counted(env):
    env.chaos("after", fail_first=1)                     # xử lý xong rồi mới trả 500
    pid = env.payment(amount=120000)
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert [a["http_status"] for a in ev["attempts"]] == [500, 200]
    s = env.stats()
    assert s["deliveries_received"][ev["id"]] == 2       # receiver nhận 2 lần...
    assert s["revenue"] == 120000                        # ...nhưng doanh thu đúng
    assert s["naive_revenue"] == 240000                  # receiver ngây thơ (cộng mỗi lần nhận) thì cộng gấp đôi
    assert s["processed_events"] == 1


def test_duplicate_delivery_is_acked_and_ignored(env):
    raw, h = signed(event())
    assert env.mc_client.post("/webhooks/payments", data=raw, headers=h).json["status"] == "applied"
    r = env.mc_client.post("/webhooks/payments", data=raw, headers=h)
    assert r.status_code == 200 and r.json["status"] == "duplicate"
    s = env.stats()
    assert s["revenue"] == 100 and s["processed_events"] == 1


# ============================================================ endpoint sập hẳn -> dead letter -> redeliver
def test_endpoint_down_exhausts_then_redeliver_succeeds(env):
    env.chaos("always")                                  # 503 + Retry-After: 1
    pid = env.payment()
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert ev["status"] == "failed" and len(ev["attempts"]) == 4                # MAX_ATTEMPTS=4
    assert ev["attempts"][-1]["outcome"] == "exhausted_attempts"
    assert all(a["http_status"] == 503 for a in ev["attempts"])
    assert env.stats()["revenue"] == 0
    assert env.gw_client.post(f"/events/{ev['id']}:redeliver").status_code == 202
    assert env.gw_client.post(f"/events/{ev['id']}:redeliver").status_code == 409   # đang pending
    env.chaos("off")
    ev2 = env.settle(ev["id"])
    assert ev2["status"] == "delivered" and len(ev2["attempts"]) == 5
    assert env.stats()["revenue"] == 120000
    assert {h["Webhook-Id"] for h in env.sent} == {ev["id"]}                    # vẫn cùng event id


def test_network_errors_are_retried(env):
    env.network_errors = 2
    pid = env.payment()
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert [a["http_status"] for a in ev["attempts"]] == [None, None, 200]
    assert ev["attempts"][0]["error"] == "ConnectionError"


def test_non_retryable_4xx_stops_immediately(env):
    # Gateway giữ secret sai -> receiver trả 401 -> không retry mù quáng
    env.gw_client.post("/webhook-endpoints", json={"url": "http://merchant.test/x", "secret": "x" * 30})
    with env.gw.tx() as c:
        c.execute("DELETE FROM endpoints WHERE secret = ?", (SECRET,))
    pid = env.payment()
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert ev["status"] == "failed" and [a["http_status"] for a in ev["attempts"]] == [401]
    assert ev["attempts"][0]["outcome"] == "non_retryable_401"


def test_time_budget_stops_retries(env, monkeypatch):
    monkeypatch.setattr(env.gw, "MAX_TOTAL", 0.0)
    env.chaos("before", fail_first=5)
    pid = env.payment()
    env.act(pid, "pay")
    ev = env.settle(env.events(pid)[0]["id"])
    assert ev["status"] == "failed" and ev["attempts"][-1]["outcome"] == "exhausted_time" and len(ev["attempts"]) == 1


# ============================================================ (c) xác thực: header + chống replay
def test_signature_required_and_verified(env):
    ev = event()
    raw, h = signed(ev)
    post = lambda r, hd: env.mc_client.post("/webhooks/payments", data=r, headers=hd)   # noqa: E731
    assert post(raw, h).status_code == 200

    assert post(raw, {k: v for k, v in h.items() if k != "Webhook-Signature"}).json["error"] == "missing_headers"
    assert post(raw, {**h, "Webhook-Signature": "v1=" + "0" * 64}).json["error"] == "bad_signature"
    assert post(raw, {**h, "Webhook-Timestamp": "abc"}).json["error"] == "bad_timestamp"
    tampered = raw.replace(b'"amount": 100', b'"amount": 999999')
    assert tampered != raw and post(tampered, h).json["error"] == "bad_signature"       # sửa body -> sai chữ ký
    _, wrong = signed(ev, secret="y" * 30)
    assert post(raw, wrong).status_code == 401
    # Sửa Webhook-Id ở header cũng làm hỏng chữ ký (id nằm trong nội dung được ký)
    assert post(raw, {**h, "Webhook-Id": "evt_other"}).status_code == 401


def test_replay_of_old_request_rejected(env):
    raw, h = signed(event(), ts=int(time.time()) - 3600)
    r = env.mc_client.post("/webhooks/payments", data=raw, headers=h)
    assert r.status_code == 401 and r.json["error"] == "timestamp_out_of_range"
    raw, h = signed(event(), ts=int(time.time()) + 3600)
    assert env.mc_client.post("/webhooks/payments", data=raw, headers=h).status_code == 401


def test_multiple_signatures_supported_for_secret_rotation(env):
    raw, h = signed(event())
    h["Webhook-Signature"] = "v1=" + "a" * 64 + " " + h["Webhook-Signature"]
    assert env.mc_client.post("/webhooks/payments", data=raw, headers=h).status_code == 200


@pytest.mark.parametrize("mutate", [
    lambda e: e.update(type="payment.exploded"),
    lambda e: e.update(sequence=0),
    lambda e: e.update(sequence="2"),
    lambda e: e["data"]["payment"].update(amount=-5),
    lambda e: e["data"]["payment"].update(amount=True),
    lambda e: e["data"].pop("payment"),
    lambda e: e.update(id="evt_khac"),                   # id body != header
])
def test_invalid_payload_rejected_400(env, mutate):
    ev = event()
    mutate(ev)
    raw = json.dumps(ev).encode()
    _, h = signed(ev, event_id="evt_1")                  # ký đúng cho body đã sửa; header id = evt_1
    r = env.mc_client.post("/webhooks/payments", data=raw, headers=h)
    assert r.status_code == 400 and env.stats()["processed_events"] == 0


# ============================================================ sai thứ tự
def test_out_of_order_events_converge(env):
    paid = event("evt_paid", "payment.paid", seq=2, status="paid", amount=100)
    refunded = event("evt_refund", "payment.refunded", seq=3, status="refunded", amount=100)
    post = lambda e: env.mc_client.post("/webhooks/payments", data=signed(e)[0], headers=signed(e)[1])   # noqa: E731
    assert post(refunded).json["status"] == "applied"    # refunded đến TRƯỚC
    assert post(paid).json["status"] == "stale"          # paid đến trễ -> bỏ qua, không "sống lại" payment
    s = env.stats()
    assert s["payments"][0]["status"] == "refunded" and s["revenue"] == 0


# ============================================================ SSRF
@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/hook", "http://169.254.169.254/latest", "http://10.0.0.5/x",
                                 "http://[::1]/x", "file:///etc/passwd", "ftp://example.com/x", "not a url"])
def test_ssrf_blocked_when_private_not_allowed(env, monkeypatch, url):
    monkeypatch.setattr(env.gw, "ALLOW_PRIVATE_URLS", False)
    r = env.gw_client.post("/webhook-endpoints", json={"url": url})
    assert r.status_code == 400 and "blocked_url" in r.json["error"]


def test_endpoint_secret_validation(env):
    r = env.gw_client.post("/webhook-endpoints", json={"url": "http://merchant.test/a", "secret": "short"})
    assert r.status_code == 400
    r = env.gw_client.post("/webhook-endpoints", json={"url": "http://merchant.test/a"})
    assert r.status_code == 201 and r.json["secret"].startswith("whsec_") and len(r.json["secret"]) >= 32


def test_worker_step_is_noop_when_nothing_due(env):
    assert env.gw.process_due_events() == 0
