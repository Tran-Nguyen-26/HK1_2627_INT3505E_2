"""
Payment Gateway — phía SENDER của webhook (Hands-on B11-12: webhook cho hệ thống thanh toán).

  POST /webhook-endpoints            đăng ký URL nhận webhook của merchant   -> {id, url, secret}
  POST /payments                     tạo payment (hỗ trợ Idempotency-Key)
  GET  /payments/<id>
  POST /payments/<id>:pay|fail|refund  đổi trạng thái -> phát sự kiện payment.paid / failed / refunded
  GET  /events[?status=]  ·  GET /events/<id>   sự kiện + nhật ký các lần gửi
  POST /events/<id>:redeliver        gửi lại thủ công sự kiện đã thất bại hẳn

Giao webhook (at-least-once):
  * Mỗi SỰ KIỆN có 1 id (evt_...) cố định — mọi lần retry đều dùng lại id này (header Webhook-Id).
  * Ký HMAC-SHA256 trên "<id>.<timestamp>.<body>"; timestamp & chữ ký tính lại ở mỗi lần gửi.
  * Retry: 2xx = xong · 408/429/5xx/lỗi mạng = thử lại · 4xx khác/3xx = dừng (sửa nguyên nhân trước).
  * Exponential backoff (1s,2s,4s...) + jitter ±20%, tôn trọng Retry-After, giới hạn số lần và tổng thời gian.
  * Hết lượt thử -> status=failed (dead letter), có thể :redeliver.
  * Lịch retry nằm trong DB (next_attempt_at) nên restart server không mất sự kiện.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import random
import secrets
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from flask import Flask, jsonify, request

DB_PATH = os.environ.get("GATEWAY_DB", "gateway.db")
BASE_DELAY = float(os.environ.get("WEBHOOK_BASE_DELAY", "1"))              # giây, lần retry đầu
MAX_DELAY = float(os.environ.get("WEBHOOK_MAX_DELAY", "60"))               # trần của 1 khoảng chờ
MAX_ATTEMPTS = int(os.environ.get("WEBHOOK_MAX_ATTEMPTS", "6"))            # tổng số lần gửi / đợt
MAX_TOTAL = float(os.environ.get("WEBHOOK_MAX_TOTAL_SECONDS", "300"))      # tổng thời gian retry / đợt
ALLOW_PRIVATE_URLS = os.environ.get("ALLOW_PRIVATE_URLS", "false").lower() == "true"  # chỉ bật khi demo local
HTTP_TIMEOUT = (2, 5)                                                      # connect, read
API_VERSION = "2026-12-01"

app = Flask(__name__)
app.json.ensure_ascii = False
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024


# ----------------------------------------------------------------------------- DB
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)   # autocommit, tự BEGIN khi cần
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def tx():
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")      # khoá ghi ngay -> 2 request cùng key không chạy song song
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db():
    with closing(db()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS payments (
                id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                status TEXT NOT NULL, seq INTEGER NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS idempotency (
                key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, payment_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS endpoints (
                id TEXT PRIMARY KEY, url TEXT NOT NULL, secret TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY, type TEXT NOT NULL, payment_id TEXT NOT NULL, endpoint_id TEXT NOT NULL,
                payload TEXT NOT NULL, status TEXT NOT NULL,              -- pending | delivered | failed
                attempts INTEGER NOT NULL DEFAULT 0,                      -- số lần gửi trong đợt hiện tại
                next_attempt_at REAL, first_attempt_at REAL,
                last_http_status INTEGER, last_error TEXT, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, n INTEGER NOT NULL, at TEXT NOT NULL,
                http_status INTEGER, error TEXT, duration_ms INTEGER, retry_in REAL, outcome TEXT NOT NULL);
        """)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# --------------------------------------------------------------------- ký & retry
def sign(secret, event_id, timestamp, body: bytes) -> str:
    msg = f"{event_id}.{timestamp}.".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def is_retryable(status, error):
    if status is None:                                  # timeout / refused / DNS...
        return not (error or "").startswith("blocked_url")
    return status in (408, 429) or status >= 500        # 4xx khác & 3xx: không retry mù quáng


def backoff_delay(attempts_made, retry_after=None, rng=random):
    """1s, 2s, 4s, ... (trần MAX_DELAY), nhân jitter 0.8-1.2; Retry-After nếu lớn hơn."""
    base = min(MAX_DELAY, BASE_DELAY * 2 ** (attempts_made - 1))
    delay = base * rng.uniform(0.8, 1.2)
    if retry_after:
        delay = max(delay, min(float(retry_after), MAX_DELAY))
    return delay


def parse_retry_after(value):
    try:
        return max(0.0, float(value)) if value else None
    except ValueError:
        return None                                     # dạng HTTP-date: bỏ qua, dùng backoff


def check_url(url):
    """Chống SSRF: chỉ http(s), không trỏ vào IP nội bộ (trừ khi ALLOW_PRIVATE_URLS)."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return "blocked_url: chỉ nhận http(s)://host/..."
    if ALLOW_PRIVATE_URLS:
        return None
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror:
        return "blocked_url: không phân giải được host"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return "blocked_url: địa chỉ nội bộ"
    return None


# ------------------------------------------------------------------------ giao hàng
def send(ev, ep):
    """Gửi 1 lần. Trả (http_status|None, error|None, retry_after|None, duration_ms)."""
    ts = str(int(time.time()))
    body = ev["payload"].encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "demo-gateway-webhooks/1.0",
        "Webhook-Id": ev["id"],                                     # cố định theo SỰ KIỆN
        "Webhook-Timestamp": ts,
        "Webhook-Signature": "v1=" + sign(ep["secret"], ev["id"], ts, body),
        "Webhook-Attempt": str(ev["attempts"] + 1),                 # chỉ để debug, không dùng để dedup
    }
    t0 = time.monotonic()
    try:
        blocked = check_url(ep["url"])
        if blocked:
            return None, blocked, None, 0
        r = requests.post(ep["url"], data=body, headers=headers, timeout=HTTP_TIMEOUT,
                          allow_redirects=False)                    # redirect có thể lách SSRF
        return r.status_code, None, parse_retry_after(r.headers.get("Retry-After")), int((time.monotonic() - t0) * 1000)
    except requests.RequestException as e:
        return None, type(e).__name__, None, int((time.monotonic() - t0) * 1000)


def deliver(event_id):
    with closing(db()) as c:
        ev = c.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        ep = c.execute("SELECT * FROM endpoints WHERE id = ?", (ev["endpoint_id"],)).fetchone() if ev else None
    if ev is None or ev["status"] != "pending" or ep is None:
        return None
    started = time.time()
    status, error, retry_after, ms = send(ev, ep)
    made = ev["attempts"] + 1
    first = ev["first_attempt_at"] or started
    retry_in = None
    if status is not None and 200 <= status < 300:
        new_status, outcome = "delivered", "delivered"
    elif not is_retryable(status, error):
        new_status, outcome = "failed", f"non_retryable_{status or error}"
    elif made >= MAX_ATTEMPTS:
        new_status, outcome = "failed", "exhausted_attempts"
    else:
        retry_in = backoff_delay(made, retry_after)
        if time.time() + retry_in - first > MAX_TOTAL:
            new_status, outcome, retry_in = "failed", "exhausted_time", None
        else:
            new_status, outcome = "pending", "will_retry"
    with tx() as c:
        n = c.execute("SELECT COUNT(*) FROM attempts WHERE event_id = ?", (event_id,)).fetchone()[0] + 1
        c.execute("INSERT INTO attempts (event_id, n, at, http_status, error, duration_ms, retry_in, outcome) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (event_id, n, now_iso(), status, error, ms, retry_in, outcome))
        c.execute("UPDATE events SET status = ?, attempts = ?, first_attempt_at = ?, next_attempt_at = ?, "
                  "last_http_status = ?, last_error = ? WHERE id = ?",
                  (new_status, made, first, time.time() + retry_in if retry_in is not None else None, status, error, event_id))
    return new_status


def process_due_events(limit=20):
    with closing(db()) as c:
        due = c.execute("SELECT id FROM events WHERE status = 'pending' AND next_attempt_at <= ? "
                        "ORDER BY next_attempt_at LIMIT ?", (time.time(), limit)).fetchall()
    for row in due:
        deliver(row["id"])
    return len(due)


def worker_loop(stop: threading.Event):
    # 1 worker duy nhất. Nhiều worker cần "claim" bản ghi (SELECT ... FOR UPDATE SKIP LOCKED) trước khi gửi.
    while not stop.is_set():
        if process_due_events() == 0:
            stop.wait(0.2)


# ----------------------------------------------------------------------- API helpers
def err(status, message):
    return jsonify(error=message), status


def payment_dto(p):
    return {"id": p["id"], "amount": p["amount"], "currency": p["currency"], "status": p["status"],
            "sequence": p["seq"], "created_at": p["created_at"]}


def emit(conn, pay, etype):
    created = now_iso()
    for ep in conn.execute("SELECT * FROM endpoints WHERE active = 1").fetchall():
        eid = new_id("evt")                              # 1 id cho mỗi sự kiện (không phải mỗi lần gửi)
        payload = {"id": eid, "type": etype, "api_version": API_VERSION, "created": created,
                   "sequence": pay["seq"],               # thứ tự trong phạm vi payment -> receiver chống sai thứ tự
                   "data": {"payment": {"id": pay["id"], "amount": pay["amount"],
                                        "currency": pay["currency"], "status": pay["status"]}}}
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        conn.execute("INSERT INTO events (id, type, payment_id, endpoint_id, payload, status, next_attempt_at, created_at) "
                     "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                     (eid, etype, pay["id"], ep["id"], body, time.time(), created))


# --------------------------------------------------------------------------- routes
@app.get("/healthz")
def healthz():
    return jsonify(status="ok")


@app.post("/webhook-endpoints")
def create_endpoint():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("url"), str):
        return err(400, "cần JSON {url: string, secret?: string}")
    blocked = check_url(body["url"])
    if blocked:
        return err(400, blocked)
    secret = body.get("secret") or "whsec_" + secrets.token_urlsafe(32)
    if not isinstance(secret, str) or len(secret) < 24:
        return err(400, "secret phải là chuỗi >= 24 ký tự")
    ep_id = new_id("we")
    with tx() as c:
        c.execute("INSERT INTO endpoints (id, url, secret) VALUES (?, ?, ?)", (ep_id, body["url"], secret))
    return jsonify(id=ep_id, url=body["url"], secret=secret), 201     # secret chỉ hiện 1 lần


@app.post("/payments")
def create_payment():
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or not isinstance(body.get("amount"), int) or isinstance(body.get("amount"), bool)
            or not 0 < body["amount"] <= 1_000_000_000 or not isinstance(body.get("currency"), str)
            or len(body["currency"]) != 3):
        return err(400, "cần JSON {amount: int > 0, currency: 'VND'}")
    key = request.headers.get("Idempotency-Key")
    req_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with tx() as c:
        if key:
            row = c.execute("SELECT * FROM idempotency WHERE key = ?", (key,)).fetchone()
            if row:
                if row["request_hash"] != req_hash:
                    return err(422, "Idempotency-Key đã dùng với payload khác")
                pay = c.execute("SELECT * FROM payments WHERE id = ?", (row["payment_id"],)).fetchone()
                resp = jsonify(payment_dto(pay))
                resp.headers["Idempotent-Replayed"] = "true"       # trả lại kết quả cũ, KHÔNG tạo payment mới
                return resp, 201
        pid = new_id("pay")
        c.execute("INSERT INTO payments (id, amount, currency, status, seq, created_at) VALUES (?, ?, ?, 'pending', 1, ?)",
                  (pid, body["amount"], body["currency"].upper(), now_iso()))
        if key:
            c.execute("INSERT INTO idempotency (key, request_hash, payment_id) VALUES (?, ?, ?)", (key, req_hash, pid))
        pay = c.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
    return jsonify(payment_dto(pay)), 201


@app.get("/payments/<pid>")
def get_payment(pid):
    with closing(db()) as c:
        pay = c.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
    return jsonify(payment_dto(pay)) if pay else err(404, "not found")


TRANSITIONS = {"pay": ("pending", "paid", "payment.paid"),
               "fail": ("pending", "failed", "payment.failed"),
               "refund": ("paid", "refunded", "payment.refunded")}


@app.post("/payments/<pid>:<action>")
def transition(pid, action):
    if action not in TRANSITIONS:
        return err(404, "action không hợp lệ (pay|fail|refund)")
    src, dst, etype = TRANSITIONS[action]
    with tx() as c:
        pay = c.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
        if pay is None:
            return err(404, "not found")
        if pay["status"] != src:
            return err(409, f"không thể {action} payment đang ở trạng thái {pay['status']}")
        c.execute("UPDATE payments SET status = ?, seq = seq + 1 WHERE id = ?", (dst, pid))
        pay = c.execute("SELECT * FROM payments WHERE id = ?", (pid,)).fetchone()
        emit(c, pay, etype)                              # cùng transaction với đổi trạng thái: không mất sự kiện
    return jsonify(payment_dto(pay))


def event_dto(ev, attempts=None):
    d = {"id": ev["id"], "type": ev["type"], "payment_id": ev["payment_id"], "status": ev["status"],
         "attempts_in_round": ev["attempts"], "last_http_status": ev["last_http_status"],
         "last_error": ev["last_error"], "created_at": ev["created_at"]}
    if attempts is not None:
        d["payload"] = json.loads(ev["payload"])
        d["attempts"] = [{k: a[k] for k in ("n", "at", "http_status", "error", "duration_ms", "retry_in", "outcome")}
                         for a in attempts]
    return d


@app.get("/events")
def list_events():
    status = request.args.get("status")
    with closing(db()) as c:
        rows = c.execute("SELECT * FROM events WHERE (? IS NULL OR status = ?) ORDER BY rowid DESC LIMIT 100",
                         (status, status)).fetchall()
    return jsonify(items=[event_dto(r) for r in rows])


@app.get("/events/<eid>")
def get_event(eid):
    with closing(db()) as c:
        ev = c.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        if ev is None:
            return err(404, "not found")
        att = c.execute("SELECT * FROM attempts WHERE event_id = ? ORDER BY n", (eid,)).fetchall()
    return jsonify(event_dto(ev, att))


@app.post("/events/<eid>:redeliver")
def redeliver(eid):
    with tx() as c:
        ev = c.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        if ev is None:
            return err(404, "not found")
        if ev["status"] != "failed":
            return err(409, f"chỉ gửi lại sự kiện failed (hiện: {ev['status']})")
        # Cùng event id -> receiver vẫn dedup được
        c.execute("UPDATE events SET status = 'pending', attempts = 0, first_attempt_at = NULL, "
                  "next_attempt_at = ? WHERE id = ?", (time.time(), eid))
    return jsonify(id=eid, status="pending"), 202


init_db()

if __name__ == "__main__":
    threading.Thread(target=worker_loop, args=(threading.Event(),), daemon=True).start()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5100)), threaded=True)
