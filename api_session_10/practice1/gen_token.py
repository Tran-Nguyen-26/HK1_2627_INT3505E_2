"""
gen_token.py — tạo JWT HS256 để tự kiểm thử app_secure.py bằng curl.

    python gen_token.py                  # token hợp lệ, sub=alice, hết hạn sau 15 phút
    python gen_token.py --sub bob        # user khác (bucket rate-limit riêng)
    python gen_token.py --expired        # token đã hết hạn  -> 401
    python gen_token.py --no-exp         # thiếu claim exp   -> 401
    python gen_token.py --wrong-secret   # sai chữ ký        -> 401
"""
import argparse
import datetime as dt
import os

import jwt

p = argparse.ArgumentParser()
p.add_argument("--sub", default="alice")
p.add_argument("--minutes", type=int, default=15)
p.add_argument("--expired", action="store_true")
p.add_argument("--no-exp", action="store_true")
p.add_argument("--wrong-secret", action="store_true")
args = p.parse_args()

secret = os.environ["JWT_SECRET"]
if args.wrong_secret:
    secret = "x" * 40

now = dt.datetime.now(dt.timezone.utc)
claims = {"sub": args.sub, "iat": now}
if not args.no_exp:
    delta = dt.timedelta(minutes=-1 if args.expired else args.minutes)
    claims["exp"] = now + delta

print(jwt.encode(claims, secret, algorithm="HS256"))
