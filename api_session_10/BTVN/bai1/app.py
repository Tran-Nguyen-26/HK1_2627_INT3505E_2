"""
BTVN Buổi 10 · Bài 1 — Flask API mẫu cho CI/CD (Dockerfile + GitHub Actions).

  GET    /healthz          liveness: process còn sống (không kiểm tra phụ thuộc)
  GET    /version          git SHA của image đang chạy (được gắn lúc docker build)
  GET    /books            danh sách sách
  POST   /books            tạo sách  {"title": str, "author": str}
  GET    /books/<id>       lấy 1 sách
  DELETE /books/<id>       xoá sách
"""
import os
import threading

from flask import Flask, jsonify, request

app = Flask(__name__)

# Gắn từ build-arg GIT_SHA trong Dockerfile -> biết chính xác commit nào đang chạy
GIT_SHA = os.environ.get("GIT_SHA", "dev")

_books = {}
_next_id = 1
_lock = threading.Lock()


def _valid_str(value, max_len=128):
    return isinstance(value, str) and 1 <= len(value.strip()) <= max_len


@app.get("/healthz")
def healthz():
    return jsonify(status="ok"), 200


@app.get("/version")
def version():
    return jsonify(git_sha=GIT_SHA), 200


@app.get("/books")
def list_books():
    return jsonify(list(_books.values())), 200


@app.post("/books")
def create_book():
    global _next_id
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not _valid_str(body.get("title")) or not _valid_str(body.get("author")):
        return jsonify(error="title và author phải là chuỗi 1-128 ký tự"), 400
    with _lock:
        book = {"id": _next_id, "title": body["title"].strip(), "author": body["author"].strip()}
        _books[_next_id] = book
        _next_id += 1
    return jsonify(book), 201


@app.get("/books/<int:book_id>")
def get_book(book_id):
    book = _books.get(book_id)
    if book is None:
        return jsonify(error="not found"), 404
    return jsonify(book), 200


@app.delete("/books/<int:book_id>")
def delete_book(book_id):
    with _lock:
        if _books.pop(book_id, None) is None:
            return jsonify(error="not found"), 404
    return "", 204


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
