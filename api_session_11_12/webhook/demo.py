"""
Demo webhook (slide 34): chạy gateway + merchant thành 2 process thật và quan sát:
  lần đầu receiver trả 500 -> sender retry -> receiver nhận lại CÙNG event ID và chỉ xử lý nghiệp vụ một lần.

Dùng:  python demo.py            (mất ~25 giây; Ctrl+C để dừng)
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
GW, MC = "http://127.0.0.1:5100", "http://127.0.0.1:5200"
FAILS = []


def say(msg=""):
    print(msg, flush=True)


def title(text):
    say(f"\n\033[1m=== {text} ===\033[0m")


def check(desc, ok):
    say(f"  [{'PASS' if ok else 'FAIL'}] {desc}")
    if not ok:
        FAILS.append(desc)


def wait_http(url, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if requests.get(url, timeout=1).ok:
                return
        except requests.RequestException:
            time.sleep(0.2)
    raise SystemExit(f"không kết nối được {url}")


def wait_event(eid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        ev = requests.get(f"{GW}/events/{eid}").json()
        if ev["status"] != "pending":
            return ev
        time.sleep(0.3)
    raise SystemExit(f"event {eid} vẫn pending")


def show_attempts(ev):
    say(f"  event {ev['id']}  ({ev['type']})  ->  \033[1m{ev['status']}\033[0m")
    for a in ev["attempts"]:
        extra = f", chờ {a['retry_in']:.1f}s rồi gửi lại" if a["retry_in"] is not None else ""
        status = a["http_status"] if a["http_status"] is not None else a["error"]
        say(f"    lần {a['n']}: HTTP {status}  [{a['outcome']}]{extra}")


def new_payment(amount, **headers):
    return requests.post(f"{GW}/payments", json={"amount": amount, "currency": "VND"}, headers=headers).json()["id"]


def pay_and_get_event(pid, action="pay"):
    requests.post(f"{GW}/payments/{pid}:{action}").raise_for_status()
    etype = {"pay": "payment.paid", "fail": "payment.failed", "refund": "payment.refunded"}[action]
    items = requests.get(f"{GW}/events").json()["items"]
    return next(e["id"] for e in items if e["payment_id"] == pid and e["type"] == etype)


def chaos(mode, fail_first=1):
    requests.post(f"{MC}/admin/chaos", json={"mode": mode, "fail_first": fail_first}).raise_for_status()


def stats():
    return requests.get(f"{MC}/stats").json()


def sign(secret, eid, ts, raw):
    return "v1=" + hmac.new(secret.encode(), f"{eid}.{ts}.".encode() + raw, hashlib.sha256).hexdigest()


def main():
    tmp = tempfile.mkdtemp(prefix="webhook-demo-")
    procs = []
    base_env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    try:
        gw_env = {**base_env, "GATEWAY_DB": f"{tmp}/gateway.db", "ALLOW_PRIVATE_URLS": "true",
                  "WEBHOOK_BASE_DELAY": "1", "WEBHOOK_MAX_ATTEMPTS": "4", "PORT": "5100"}
        procs.append(subprocess.Popen([sys.executable, "gateway.py"], cwd=HERE, env=gw_env,
                                      stdout=open(f"{tmp}/gateway.log", "w"), stderr=subprocess.STDOUT))
        wait_http(f"{GW}/healthz")
        ep = requests.post(f"{GW}/webhook-endpoints", json={"url": f"{MC}/webhooks/payments"}).json()
        secret = ep["secret"]
        say(f"Gateway :5100 đã chạy. Đăng ký endpoint {ep['id']} -> {ep['url']}")
        say("Secret được cấp một lần; merchant lưu vào biến môi trường WEBHOOK_SECRET.")

        mc_env = {**base_env, "MERCHANT_DB": f"{tmp}/merchant.db", "WEBHOOK_SECRET": secret,
                  "ENABLE_CHAOS": "true", "PORT": "5200"}
        procs.append(subprocess.Popen([sys.executable, "merchant.py"], cwd=HERE, env=mc_env,
                                      stdout=open(f"{tmp}/merchant.log", "w"), stderr=subprocess.STDOUT))
        wait_http(f"{MC}/healthz")
        say("Merchant :5200 đã chạy (ENABLE_CHAOS=true để giả lập lỗi).")

        # ------------------------------------------------------------------ 1
        title("1. Đường đi bình thường: payment.paid giao 1 lần")
        pid = new_payment(120000)
        eid = pay_and_get_event(pid)
        ev = wait_event(eid)
        show_attempts(ev)
        last = stats()["last_delivery"]
        say("  Header receiver nhận được:")
        for k, v in last["headers"].items():
            say(f"    {k}: {v[:44]}{'...' if len(v) > 44 else ''}")
        say("  Payload:")
        say("    " + json.dumps(last["body"], ensure_ascii=False, indent=2).replace("\n", "\n    "))
        check("giao thành công ngay lần 1", ev["status"] == "delivered" and len(ev["attempts"]) == 1)
        check("doanh thu = 120000", stats()["revenue"] == 120000)

        # ------------------------------------------------------------------ 2
        title("2. Receiver trả 500 lần đầu -> sender retry (backoff) -> xử lý nghiệp vụ một lần")
        chaos("before", 1)
        pid = new_payment(250000)
        t0 = time.time()
        ev = wait_event(pay_and_get_event(pid))
        show_attempts(ev)
        s = stats()
        say(f"  receiver nhận {s['deliveries_received'][ev['id']]} lần, cùng event id {ev['id']}")
        say(f"  revenue={s['revenue']}   (xử lý đúng 1 lần; mất {time.time() - t0:.1f}s)")
        check("lần 1 = 500, lần 2 = 200", [a["http_status"] for a in ev["attempts"]] == [500, 200])
        check("cùng event id ở 2 lần gửi", s["deliveries_received"][ev["id"]] == 2)
        check("doanh thu 120000 + 250000 = 370000", s["revenue"] == 370000)

        # ------------------------------------------------------------------ 3
        title("3. Nhận TRÙNG: receiver xử lý xong nhưng mất ack (trả 500 sau khi commit)")
        chaos("after", 1)
        before = stats()
        pid = new_payment(500000)
        ev = wait_event(pay_and_get_event(pid))
        show_attempts(ev)
        s = stats()
        say(f"  revenue          = {s['revenue']:>8}   <- chống trùng theo event id (đúng: +500000)")
        say(f"  naive_revenue    = {s['naive_revenue']:>8}   <- cộng mỗi lần nhận (sai: +1000000)")
        check("receiver nhận event 2 lần", s["deliveries_received"][ev["id"]] == 2)
        check("doanh thu chỉ tăng 500000", s["revenue"] - before["revenue"] == 500000)
        check("bản cộng-mỗi-lần-nhận tăng gấp đôi (minh hoạ lỗi)",
              s["naive_revenue"] - before["naive_revenue"] == 1000000)

        # ------------------------------------------------------------------ 4
        title("4. Endpoint sập (503 + Retry-After) -> hết lượt thử -> dead letter -> gửi lại thủ công")
        chaos("always")
        pid = new_payment(70000)
        ev = wait_event(pay_and_get_event(pid))
        show_attempts(ev)
        check("failed sau 4 lần (WEBHOOK_MAX_ATTEMPTS=4)", ev["status"] == "failed" and len(ev["attempts"]) == 4)
        chaos("off")
        r = requests.post(f"{GW}/events/{ev['id']}:redeliver")
        say(f"  POST /events/{ev['id']}:redeliver -> {r.status_code}")
        ev2 = wait_event(ev["id"])
        show_attempts(ev2)
        check("gửi lại thủ công thành công", ev2["status"] == "delivered")

        # ------------------------------------------------------------------ 5
        title("5. Xác thực: giả mạo và replay bị chặn (401), không retry mù quáng")
        body = {"id": "evt_forged", "type": "payment.paid", "sequence": 2,
                "data": {"payment": {"id": "pay_forged", "amount": 999999999, "currency": "VND", "status": "paid"}}}
        raw = json.dumps(body).encode()
        now = str(int(time.time()))

        def post(headers):
            return requests.post(f"{MC}/webhooks/payments", data=raw, headers={"Content-Type": "application/json", **headers})
        r1 = post({"Webhook-Id": "evt_forged", "Webhook-Timestamp": now, "Webhook-Signature": "v1=" + "0" * 64})
        old = str(int(time.time()) - 3600)
        r2 = post({"Webhook-Id": "evt_forged", "Webhook-Timestamp": old,
                   "Webhook-Signature": sign(secret, "evt_forged", old, raw)})
        r3 = post({})
        say(f"  chữ ký sai        -> {r1.status_code} {r1.json()}")
        say(f"  replay (cũ 1 giờ) -> {r2.status_code} {r2.json()}")
        say(f"  thiếu header      -> {r3.status_code} {r3.json()}")
        check("cả 3 đều 401", {r1.status_code, r2.status_code, r3.status_code} == {401})
        check("không có payment giả nào được ghi", all(p["id"] != "pay_forged" for p in stats()["payments"]))

        # ------------------------------------------------------------------ 6
        title("6. Sai thứ tự: refunded (seq 3) đến TRƯỚC paid (seq 2)")

        def send(eid, etype, seq, status):
            b = {"id": eid, "type": etype, "sequence": seq,
                 "data": {"payment": {"id": "pay_ooo", "amount": 40000, "currency": "VND", "status": status}}}
            rw = json.dumps(b).encode()
            ts = str(int(time.time()))
            return requests.post(f"{MC}/webhooks/payments", data=rw, headers={
                "Content-Type": "application/json", "Webhook-Id": eid, "Webhook-Timestamp": ts,
                "Webhook-Signature": sign(secret, eid, ts, rw)}).json()
        say(f"  gửi refunded(seq 3) -> {send('evt_ooo_2', 'payment.refunded', 3, 'refunded')}")
        say(f"  gửi paid(seq 2)     -> {send('evt_ooo_1', 'payment.paid', 2, 'paid')}")
        pay = next(p for p in stats()["payments"] if p["id"] == "pay_ooo")
        say(f"  trạng thái cuối: {pay['status']} (last_seq={pay['last_seq']})")
        check("payment kết thúc ở 'refunded', paid đến trễ bị bỏ qua", pay["status"] == "refunded")

        # ------------------------------------------------------------------ 7
        title("7. Idempotency-Key trên POST /payments (phía sender)")
        h = {"Idempotency-Key": "pay_8f2a"}
        a = requests.post(f"{GW}/payments", json={"amount": 5000, "currency": "VND"}, headers=h)
        b = requests.post(f"{GW}/payments", json={"amount": 5000, "currency": "VND"}, headers=h)
        c = requests.post(f"{GW}/payments", json={"amount": 9999, "currency": "VND"}, headers=h)
        say(f"  lần 1: {a.status_code} id={a.json()['id']}")
        say(f"  lần 2: {b.status_code} id={b.json()['id']}  Idempotent-Replayed={b.headers.get('Idempotent-Replayed')}")
        say(f"  cùng key, khác payload: {c.status_code}")
        check("gọi lại cùng key trả payment cũ, không tạo p_2", a.json()["id"] == b.json()["id"])
        check("cùng key khác payload bị từ chối (422)", c.status_code == 422)

        title("Kết quả")
        if FAILS:
            say(f"\033[31m{len(FAILS)} kiểm tra FAIL:\033[0m " + "; ".join(FAILS))
        else:
            say("\033[32mTất cả kiểm tra PASS\033[0m")
        say(f"Log: {tmp}/gateway.log, {tmp}/merchant.log")
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
