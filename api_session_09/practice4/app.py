from flask import Flask, request, jsonify

import gateway
from gateway import dispatch

app = Flask(__name__)
app.json.ensure_ascii = False


@app.route("/orders", methods=["POST"])
def create_order():
    body = request.get_json(silent=True) or {}
    which, result = dispatch(body)
    resp = jsonify(result)
    resp.headers["X-Order-Handler"] = which
    return resp, (201 if which == "v2" else 200)


# Mô phỏng "dashboard" để đổi V2_PERCENT khi chạy (case 4)
@app.route("/admin/v2-percent", methods=["PUT"])
def set_percent():
    pct = (request.get_json(silent=True) or {}).get("percent")
    if not isinstance(pct, int) or not 0 <= pct <= 100:
        return {"error": "percent must be int 0..100"}, 400
    gateway.V2_PERCENT = pct
    return {"V2_PERCENT": gateway.V2_PERCENT}


if __name__ == "__main__":
    app.run(port=5003, debug=True)
