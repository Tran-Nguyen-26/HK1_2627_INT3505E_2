"""SDK bọc UetShop API: ẩn URL/HTTP, tự retry 429 / 5xx, trả dữ liệu có kiểu."""
import time
from dataclasses import dataclass
from urllib.parse import quote

import requests


class APIError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(f"{status} {code}: {message}")
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class Usage:
    cid: str
    calls: int
    cost_usd: float
    version: str


class UetShopClient:
    def __init__(self, api_key, base="http://localhost:5000", retries=3, timeout=10):
        if not api_key.startswith(("sk_live_", "sk_test_")):
            raise ValueError("key phải bắt đầu bằng sk_test_ hoặc sk_live_")
        if retries < 1:
            raise ValueError("retries phải >= 1")
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {api_key}"
        self.base = base.rstrip("/")
        self.retries, self.timeout = retries, timeout

    def pricing(self) -> dict:
        return self._request("GET", "/api/v1/pricing")

    def usage(self, cid: str, tier: str = "free") -> Usage:
        data = self._request("GET", f"/api/v1/usage/{quote(cid, safe='')}",
                             params={"tier": tier})
        return Usage(data["cid"], data["calls"], data["cost_usd"], data["v"])

    def _request(self, method, path, **kw):
        for attempt in range(self.retries):
            r = self.session.request(method, f"{self.base}{path}",
                                     timeout=self.timeout, **kw)
            if r.status_code == 429 or r.status_code >= 500:
                if attempt < self.retries - 1:
                    time.sleep(2 ** attempt)  # exponential backoff: 1s, 2s, 4s...
                continue
            if r.ok:
                return r.json()
            raise self._error(r)  # 4xx khác: không retry
        raise APIError("max_retries", f"thử {self.retries} lần vẫn lỗi", r.status_code)

    @staticmethod
    def _error(r):
        try:
            err = r.json()["error"]
            return APIError(err.get("code", "?"), err.get("message", r.text), r.status_code)
        except (ValueError, KeyError, TypeError, AttributeError):
            # server trả body không phải JSON (vd trang lỗi HTML mặc định của Flask)
            return APIError("http_error", r.text.strip(), r.status_code)
