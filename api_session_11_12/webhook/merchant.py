"""
Merchant — phía RECEIVER của webhook.

  POST /webhooks/payments     nhận sự kiện payment.paid | payment.failed | payment.refunded
  GET  /stats                 doanh thu, trạng thái payment, số lần nhận từng event
  POST /admin/chaos           (chỉ khi ENABLE_CHAOS=true) giả lập lỗi để demo retry

Receiver phải an toàn trước 4 chuyện:
  1. Giả mạo / replay     -> verify HMAC trên RAW body + kiểm tra timestamp (±5 phút)  => 401
  2. Gửi lại / nhận trùng -> dedup theo event id, ghi "đã xử lý" CÙNG transaction với tác động nghiệp vụ
  3. Sai thứ tự           -> mỗi payment có `sequence`; bỏ qua sự kiện cũ hơn trạng thái đang giữ
  4. Lỗi tạm thời         -> trả 5xx để sender retry; trả 2xx ngay khi đã xử lý (kể cả duplicate)

Doanh thu tính từ TRẠNG THÁI payment (tổng amount của payment đang 'paid'), không cộng dồn theo số lần nhận.
`naive_revenue` cộng mỗi lần nhận để so sánh: nó sai ngay khi có retry.
"""
import hashlib
import hmac
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

from flask import Flask, jsonify, request

DB_PATH = os.environ.get("MERCHANT_DB", "merchant.db")
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]            # secret do gateway cấp khi đăng ký endpoint
TOLERANCE = int(os.environ.get("TIMESTAMP_TOLERANCE_SECONDS", "300"))
ENABLE_CHAOS = os.environ.get("ENABLE_CHAOS", "false").lower() == "true"
EVENT_TYPES = {"payment.paid", "payment.failed", "payment.refunded"}

if len(WEBHOOK_SECRET) < 24:
    raise RuntimeError("WEBHOOK_SECRET phải dài >= 24 ký tự")

app = Flask(__name__)
app.json.ensure_ascii = False
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024            # chặn body khổng lồ

_lock = threading.Lock()
_seen = {}                                               # event id -> số lần nhận (chỉ để quan sát/demo)
_chaos = {"mode": "off", "fail_first": 1}
_last_delivery = {}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def tx():
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db():
    with closing(db()) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
            CREATE TABLE IF NOT EXISTS processed_events (event_id TEXT PRIMARY KEY, outcome TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS payments (
                id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                status TEXT NOT NULL, last_seq INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
            INSERT OR IGNORE INTO counters (name, value) VALUES ('naive_revenue', 0);
        """)


# ------------------------------------------------------------------ xác thực
def verify_signature(raw: bytes, headers):
    """Trả None nếu hợp lệ, ngược lại trả mã lỗi. Dùng RAW body (không parse rồi dump lại)."""
    wid = headers.get("Webhook-Id")
    ts = headers.get("Webhook-Timestamp")
    sig = headers.get("Webhook-Signature", "")
    if not wid or not ts or not sig:
        return "missing_headers"
    try:
        ts_int = int(ts)
    except ValueError:
        return "bad_timestamp"
    if abs(time.time() - ts_int) > TOLERANCE:
        return "timestamp_out_of_range"                  # chặn replay request cũ
    expected = hmac.new(WEBHOOK_SECRET.encode(), f"{wid}.{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    # Header có thể chứa nhiều chữ ký (đang xoay secret): "v1=aaa v1=bbb"
    for part in sig.split():
        if part.startswith("v1=") and hmac.compare_digest(part[3:], expected):
            return None
    return "bad_signature"


def validate_event(ev, header_id):
    if not isinstance(ev, dict):
        return "body phải là JSON object"
    if ev.get("id") != header_id:
        return "id trong body khác header Webhook-Id"
    if ev.get("type") not in EVENT_TYPES:
        return "type không hỗ trợ"
    seq = ev.get("sequence")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return "sequence phải là số nguyên >= 1"
    pay = (ev.get("data") or {}).get("payment")
    if (not isinstance(pay, dict) or not isinstance(pay.get("id"), str) or not isinstance(pay.get("currency"), str)
            or not isinstance(pay.get("amount"), int) or isinstance(pay.get("amount"), bool) or pay["amount"] <= 0
            or not isinstance(pay.get("status"), str)):
        return "data.payment thiếu/sai trường"
    return None


# ------------------------------------------------------------------ nghiệp vụ
def apply_event(conn, ev):
    """Áp sự kiện vào trạng thái payment. Trả 'applied' | 'stale'."""
    p, seq = ev["data"]["payment"], ev["sequence"]
    row = conn.execute("SELECT last_seq FROM payments WHERE id = ?", (p["id"],)).fetchone()
    if row is None:
        conn.execute("INSERT INTO payments (id, amount, currency, status, last_seq) VALUES (?, ?, ?, ?, ?)",
                     (p["id"], p["amount"], p["currency"], p["status"], seq))
    elif seq > row["last_seq"]:
        conn.execute("UPDATE payments SET amount = ?, status = ?, last_seq = ? WHERE id = ?",
                     (p["amount"], p["status"], seq, p["id"]))
    else:
        return "stale"                                   # đến trễ: trạng thái hiện tại đã mới hơn
    return "applied"


def simulate_failure(event_id, phase):
    """phase = 'before' (trước khi xử lý) | 'after' (đã commit nhưng mất ack). Trả Response hoặc None."""
    mode, n = _chaos["mode"], _chaos["fail_first"]
    if mode == "off":
        return None
    count = _seen[event_id]
    if mode == "always" and phase == "before":
        resp = jsonify(error="service unavailable")
        resp.headers["Retry-After"] = "1"                # sender phải tôn trọng
        return resp, 503
    if mode == phase and count <= n:
        return jsonify(error="simulated failure"), 500
    return None


@app.post("/webhooks/payments")
def receive():
    raw = request.get_data()
    problem = verify_signature(raw, request.headers)
    if problem:
        return jsonify(error=problem), 401               # 401: sender KHÔNG retry mù quáng
    ev = request.get_json(silent=True, force=True)
    problem = validate_event(ev, request.headers.get("Webhook-Id"))
    if problem:
        return jsonify(error=problem), 400
    eid = ev["id"]

    with _lock:
        _seen[eid] = _seen.get(eid, 0) + 1
        _last_delivery.update(headers={k: v for k, v in request.headers.items() if k.lower().startswith("webhook-")},
                              body=ev)

    if ENABLE_CHAOS:
        fail = simulate_failure(eid, "before")
        if fail:
            return fail

    if ev["type"] == "payment.paid":
        # Receiver "ngây thơ" (chỉ để so sánh): cộng tiền MỖI LẦN nhận, không dedup -> sai khi sender retry.
        with tx() as c:
            c.execute("UPDATE counters SET value = value + ? WHERE name = 'naive_revenue'",
                      (ev["data"]["payment"]["amount"],))

    with tx() as c:
        # Dedup + tác động nghiệp vụ trong CÙNG 1 transaction: hoặc cả hai, hoặc không cái nào.
        if c.execute("INSERT OR IGNORE INTO processed_events (event_id, outcome) VALUES (?, 'pending')",
                     (eid,)).rowcount == 0:
            return jsonify(status="duplicate", event_id=eid), 200    # đã xử lý -> ack để sender dừng
        outcome = apply_event(c, ev)
        c.execute("UPDATE processed_events SET outcome = ? WHERE event_id = ?", (outcome, eid))

    if ENABLE_CHAOS:
        fail = simulate_failure(eid, "after")            # nghiệp vụ đã chạy nhưng sender không nhận được 2xx
        if fail:
            return fail
    return jsonify(status=outcome, event_id=eid), 200


# -------------------------------------------------------------------- quan sát
@app.get("/stats")
def stats():
    with closing(db()) as c:
        pays = [dict(r) for r in c.execute("SELECT * FROM payments ORDER BY id").fetchall()]
        revenue = c.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'paid'").fetchone()[0]
        naive = c.execute("SELECT value FROM counters WHERE name = 'naive_revenue'").fetchone()[0]
        processed = c.execute("SELECT COUNT(*) FROM processed_events").fetchone()[0]
    out = {"revenue": revenue, "naive_revenue": naive, "processed_events": processed, "payments": pays,
           "deliveries_received": dict(_seen)}
    if ENABLE_CHAOS:
        out["last_delivery"] = dict(_last_delivery)
    return jsonify(out)


@app.post("/admin/chaos")
def chaos():
    if not ENABLE_CHAOS:
        return jsonify(error="not found"), 404
    body = request.get_json(silent=True) or {}
    mode = body.get("mode", "off")
    if mode not in ("off", "before", "after", "always"):
        return jsonify(error="mode: off|before|after|always"), 400
    with _lock:
        _chaos.update(mode=mode, fail_first=int(body.get("fail_first", 1)))
        _seen.clear()
    return jsonify(_chaos)


@app.get("/healthz")
def healthz():
    return jsonify(status="ok")


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5200)), threaded=True)
