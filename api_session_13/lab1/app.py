# Lab 1 - /pricing + /usage: cache + version header
from flask import Flask, abort, jsonify, request

VERSION = "2026-08-31"  # đổi mỗi khi đổi giá để invalidate cache

# tier: (quota miễn phí mỗi kỳ, USD / 1000 call vượt quota). None = không giới hạn
TIERS = {
    "free": (10_000, 0.50),
    "pro": (1_000_000, 0.30),
    "ent": (None, 0.10),
}

# Giả lập số call đã ghi nhận (thực tế lấy từ Redis / DB)
CALL_COUNTS = {"c1": 1_200, "c2": 25_000, "c3": 1_500_000}

app = Flask(__name__)


def _call_count(cid):
    return CALL_COUNTS.get(cid, 0)


@app.get("/api/v1/pricing")  # cho phép CDN/client cache 60s
def get_pricing():
    r = jsonify({"v": VERSION, "tiers": TIERS})
    r.headers["X-Pricing-Version"] = VERSION  # client tự kiểm tra
    r.headers["Cache-Control"] = "public, max-age=60"
    return r


@app.get("/api/v1/usage/<cid>")  # KHÔNG cache
def get_usage(cid):
    info = TIERS.get(request.args.get("tier", "free"))
    if info is None:
        abort(400, description="tier phải là free, pro hoặc ent")
    quota, rate = info
    calls = _call_count(cid)
    billable = 0 if quota is None else max(0, calls - quota)
    r = jsonify({
        "cid": cid,
        "calls": calls,
        "cost_usd": round(billable / 1000 * rate, 4),
        "v": VERSION,
    })
    r.headers["Cache-Control"] = "no-store"
    return r
