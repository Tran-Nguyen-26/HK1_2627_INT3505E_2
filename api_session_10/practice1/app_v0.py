"""
app_v0.py — Phiên bản ban đầu (CHƯA bảo vệ), điểm xuất phát của bài tập 5.4.

Chỉ có POST /items trả JSON cố định. Các lỗ hổng (theo OWASP API Top 10 2023):
  - Không xác thực           -> API2 Broken Authentication
  - Không giới hạn request   -> API4 Unrestricted Resource Consumption
  - Không validate input     -> có thể nhận bất kỳ body nào
  - debug=True, secret cứng  -> API8 Security Misconfiguration
  - Không có security header
"""
from flask import Flask

app = Flask(__name__)
app.config["SECRET_KEY"] = "dev-secret-123"  # SAI: secret hard-code trong code


@app.post("/items")
def create_item():
    return {"id": 42, "name": "book"}, 201


if __name__ == "__main__":
    app.run(debug=True, port=5000)  # SAI: debug=True lộ stack trace / debugger
