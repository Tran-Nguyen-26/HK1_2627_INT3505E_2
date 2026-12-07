# Thiết kế webhook cho hệ thống thanh toán (Hands-on B11–12)

Cổng thanh toán (gateway) thông báo cho merchant khi giao dịch đổi trạng thái: `paid`, `failed`, `refunded`.
Code chạy được: [gateway.py](gateway.py) (sender) · [merchant.py](merchant.py) (receiver) · [demo.py](demo.py) · [test_webhook.py](test_webhook.py).

## a) Payload của sự kiện `payment.paid`

```http
POST /webhooks/payments HTTP/1.1
Content-Type: application/json
Webhook-Id: evt_00800c3741f44af0
Webhook-Timestamp: 1796655983
Webhook-Signature: v1=bbe97b0b2c842b73855f4c0a580d5895774f41d26...
Webhook-Attempt: 1
```
```json
{
  "id": "evt_00800c3741f44af0",
  "type": "payment.paid",
  "api_version": "2026-12-01",
  "created": "2026-12-07T15:06:23+00:00",
  "sequence": 2,
  "data": {
    "payment": { "id": "pay_4d4f2ffbcf3449f2", "amount": 120000, "currency": "VND", "status": "paid" }
  }
}
```

| Trường | Vì sao cần |
|---|---|
| `id` | **Một id cho mỗi sự kiện, không phải mỗi lần gửi.** Retry vẫn giữ nguyên → receiver dùng nó để chống xử lý trùng |
| `type` | Receiver định tuyến xử lý; thêm loại mới không làm hỏng receiver cũ (bỏ qua loại lạ) |
| `api_version` | Cho phép đổi cấu trúc payload mà không phá merchant đang chạy |
| `created` | Thời điểm sự kiện xảy ra (khác thời điểm gửi) — dùng để audit |
| `sequence` | Số thứ tự **trong phạm vi payment** (pending=1, paid=2, refunded=3). Receiver dùng để bỏ qua sự kiện đến trễ |
| `data.payment` | Ảnh chụp tối thiểu (id, số tiền, trạng thái). Không chứa dữ liệu thẻ/PII; chi tiết hơn thì merchant gọi `GET /payments/{id}` |

## b) Merchant sập ở lần gửi đầu; nhận cùng sự kiện hai lần

**Server (sender) làm gì?** Retry theo chính sách, không gửi lại ngay lập tức liên tục:

| Kết quả của merchant | Hành động |
|---|---|
| `2xx` | Xong |
| `408`, `429`, `5xx`, timeout, lỗi mạng | **Thử lại** — exponential backoff 1s, 2s, 4s… (trần 60s) × jitter ±20%; nếu có `Retry-After` thì chờ ít nhất bằng đó |
| `400/401/403/404`, `3xx` | **Dừng** — retry không sửa được nguyên nhân (sai chữ ký, sai URL…) |
| Hết 6 lần hoặc quá 5 phút | `status=failed` (dead letter); ops/merchant gọi `POST /events/{id}:redeliver` — **cùng event id** |

Lịch retry lưu trong DB (`next_attempt_at`) nên restart sender không mất sự kiện. Sự kiện được ghi **cùng transaction** với việc đổi trạng thái payment, nên không có chuyện đã `paid` mà quên phát sự kiện.

**Merchant nhận trùng thì sao?** Webhook có retry là **at-least-once**: trùng là chuyện bình thường (vd merchant xử lý xong nhưng mất response). Nếu cộng tiền vào doanh thu mỗi lần nhận thì doanh thu bị gấp đôi — demo kịch bản 3: `revenue=+500000` (đúng) so với `naive_revenue=+1000000` (sai).
Cách xử lý ở merchant:
1. Trong **một transaction**: `INSERT INTO processed_events(event_id)` + áp tác động nghiệp vụ. Insert trùng → bỏ qua và trả `200 duplicate` để sender dừng retry.
2. Tính doanh thu từ **trạng thái** payment (tổng `amount` của payment đang `paid`) thay vì cộng dồn.
3. Sự kiện đến sai thứ tự: bỏ qua nếu `sequence` ≤ `last_seq` đang giữ (demo kịch bản 6: `refunded` đến trước `paid` → vẫn kết thúc ở `refunded`).

## c) Header xác thực và cơ chế bỏ qua sự kiện đã xử lý

**Xác thực** — HMAC-SHA256 với secret riêng của từng endpoint (cấp một lần khi đăng ký):

```
Webhook-Signature = "v1=" + hex( HMAC_SHA256(secret, "<Webhook-Id>.<Webhook-Timestamp>." + <raw body>) )
```
Receiver kiểm tra theo thứ tự:
1. Có đủ 3 header `Webhook-Id`, `Webhook-Timestamp`, `Webhook-Signature` → thiếu: `401`.
2. `|now − timestamp| ≤ 5 phút` → chặn **replay** request cũ bị bắt được: `401`.
3. Tính lại HMAC trên **raw body** (không parse rồi dump lại) và so bằng `hmac.compare_digest` (chống timing attack): `401`.
4. `id` trong body phải trùng header `Webhook-Id`; payload sai cấu trúc: `400`.

Ghi chú: `Webhook-Id` nằm trong nội dung được ký nên không thể sửa riêng header; header chữ ký có thể chứa nhiều giá trị (`v1=a v1=b`) để **xoay secret** không downtime; timestamp và chữ ký được tính lại ở mỗi lần gửi, `Webhook-Id` thì không đổi.

**Bỏ qua sự kiện đã xử lý** — bảng `processed_events(event_id PRIMARY KEY)` ở merchant, ghi cùng transaction với nghiệp vụ (xem mục b). Khóa dedup là `event id`, **không phải** `Webhook-Attempt` hay timestamp. Thứ tự trong receiver: verify → validate → dedup+xử lý → trả 2xx. Lỗi trong khi xử lý → rollback (kể cả dòng dedup) → trả 5xx → sender retry được.

**Phía sender** còn có: chống SSRF khi merchant đăng ký URL (chỉ http/https, chặn IP loopback/private/link-local, không theo redirect), `Idempotency-Key` trên `POST /payments` (cùng key + cùng payload → trả payment cũ; khác payload → `422`).

## Đánh đổi và giới hạn của bản demo

- Giao **at-least-once**, không phải exactly-once: receiver bắt buộc idempotent. Hết lượt thử vẫn có thể mất sự kiện → cần `:redeliver` hoặc API liệt kê sự kiện để merchant đối soát.
- Không đảm bảo thứ tự giao: dựa vào `sequence`, nên receiver cần lưu `last_seq` theo từng payment.
- 1 worker gửi trong process, SQLite: đủ cho demo. Production cần hàng đợi/claim bản ghi để chạy nhiều worker, và API quản trị của gateway cần xác thực.
- Kiểm tra SSRF tại thời điểm đăng ký và trước mỗi lần gửi vẫn có khe hở DNS rebinding; production nên gửi qua egress proxy chặn dải nội bộ.
- Mỗi endpoint có sự kiện (và id) riêng; nhiều endpoint thì mỗi endpoint retry độc lập, endpoint chậm không chặn endpoint khác.

## Chạy thử

```bash
cd api_session_11_12/webhook
python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt
pytest -v          # 49 test
python demo.py     # 7 kịch bản, 2 process thật (~25 giây)
```
