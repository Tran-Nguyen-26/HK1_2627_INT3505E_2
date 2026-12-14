# DiaChi34 API (MVP)

Đổi tỉnh/thành trong địa chỉ cũ (63) sang đơn vị mới (34) theo Nghị quyết 202/2025/QH15. MVP mới xử lý **cấp tỉnh**, tên tỉnh ở đoạn cuối địa chỉ. Xem [business plan](business_plan.pdf).

## Chạy (trong thư mục này)

```bash
python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt
flask --app app run --port 5002      # test: pytest -q tests/
```

Key demo: `demo-key-1`, `demo-key-2`; admin: `admin-key` (đổi qua `API_KEYS`, `ADMIN_KEY`, `RATE_LIMIT`).

## Ví dụ curl và response mong đợi

```bash
B=http://127.0.0.1:5002/api/v1; K="X-API-Key: demo-key-1"

curl -X POST $B/conversions -H "$K" -H "Content-Type: application/json" \
  -d '{"address":"TP Vĩnh Yên, tỉnh Vĩnh Phúc"}'
# 201 {"id":1,"old_province":"Vĩnh Phúc","new_province":"Phú Thọ","changed":true,...}

curl "$B/conversions?limit=20&offset=0" -H "$K"
# 200 {"items":[{"id":1,"new_province":"Phú Thọ",...}],"total":1,"limit":20,"offset":0}

curl $B/conversions/1 -H "$K"
# 200 {"id":1,"old_province":"Vĩnh Phúc","new_province":"Phú Thọ",...}

curl $B/conversions -H "X-API-Key: sai"
# 401 {"error":{"code":"unauthorized","message":"thiếu hoặc sai header X-API-Key"}}

curl -i $B/provinces -H "X-API-Key: demo-key-2"
# 200, header X-RateLimit-Remaining: 29  (quá 30 lần/phút: 429, code "rate_limited")

curl $B/admin/metrics -H "X-Admin-Key: admin-key"
# 200 {"today_calls":5,"today_errors":1,"avg_latency_ms_today":2.814,
#      "api_mau_30d":2,"successful_conversions_7d":1}
```
