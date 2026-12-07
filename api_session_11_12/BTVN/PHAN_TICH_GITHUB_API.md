# Phân tích GitHub REST API theo API Design Patterns (Buổi 11–12)

**Đề bài:** phân tích một API công khai, liệt kê các pattern nó dùng và chỉ ra ít nhất một anti-pattern.
**API chọn:** GitHub REST API v3 (`https://api.github.com`) — công khai, gọi được bằng curl, có OpenAPI spec chính thức.

## Phương pháp và giới hạn

- **Gọi API thật** bằng curl, không dùng token (nên chỉ thử được các `GET` công khai, trên repo `pallets/flask`).
- **Đo trên OpenAPI spec chính thức** (`github/rest-api-description`, bản `api.github.com.json`, *GitHub v3 REST API 1.1.4*, tải ngày 2026-12-07): **845 path, 1.288 operation** (669 GET · 201 POST · 142 PUT · 80 PATCH · 196 DELETE). Script đo: [analyze_github_api.py](analyze_github_api.py). Spec thay đổi theo thời gian nên con số có thể lệch nhẹ nếu chạy lại.
- Những gì **không kiểm chứng được** do không có token ghi (ví dụ gọi `POST` hai lần để xem có tạo trùng không) được nói rõ ở từng mục, không suy đoán thành kết luận.

## 1. Các pattern GitHub đang dùng

| # | Pattern (slide) | GitHub làm thế nào | Bằng chứng |
|---|---|---|---|
| 1 | **Standard methods** (6) | GET đọc/liệt kê, POST tạo, DELETE xóa; thành công thường trả `201`/`204` | Spec: 669 GET, 201 POST, 196 DELETE; 324 response khai báo `204` |
| 2 | **Partial update — PATCH** (10) | Sửa một phần bằng PATCH, chỉ gửi trường cần đổi | `PATCH /repos/{owner}/{repo}/issues/{n}` nhận tùy chọn `title, body, state, labels, assignees…` (80 PATCH toàn API) |
| 3 | **Phân trang** (15) | `per_page` + header `Link` (`rel="next"`) | Live: `link: <…/issues?per_page=2&state=all&…&page=2>; rel="next"`; 213 response khai báo header `Link` |
| 4 | **Lọc bằng query params** (16) | Lọc ngay trên collection, kết hợp với phân trang | Live: `GET /repos/pallets/flask/issues?state=all&per_page=2` |
| 5 | **Association resource** (24) | Quan hệ có metadata → tài nguyên riêng, có CRUD | `PUT /orgs/{org}/memberships/{username}` body `{role}`; `PUT /repos/{owner}/{repo}/collaborators/{username}` body `{permission}` |
| 6 | **Add/remove không metadata** (25) | Quan hệ thuần túy → `PUT`/`DELETE` trên "liên kết" | `PUT`/`DELETE /user/starred/{owner}/{repo}`, `/gists/{id}/star`; 32/142 PUT không có body |
| 7 | **Tham chiếu + nhúng** (23) | Vừa có URL tham chiếu, vừa nhúng sẵn object liên quan | Live: issue có `repository_url`, `comments_url` **và** nhúng `user` (19 trường) |
| 8 | **Webhook + xác thực + gửi lại** (28–30) | Đẩy sự kiện, ký HMAC, có API xem và gửi lại các lần giao | Spec: 276 định nghĩa sự kiện webhook, header `X-GitHub-Delivery` + `X-Hub-Signature-256` (HMAC-SHA256); `GET /app/hook/deliveries`, `POST …/deliveries/{id}/attempts` |
| 9 | **Rate limit + hướng dẫn retry** (31) | Báo hạn mức qua header, `429` + `Retry-After` | Live: `x-ratelimit-limit: 60`, `-remaining`, `-used`, `-reset`, `-resource: core`; spec: 20 operation khai báo `429`, `Retry-After` xuất hiện 3 lần |
| 10 | **Conditional request / cache** (bổ sung) | `ETag` + `If-None-Match` → `304`, `Cache-Control: max-age=60` | Live: gửi lại `If-None-Match` với ETag vừa nhận → `HTTP/2 304`; spec: 160 operation khai báo `304` |
| 11 | **Versioning bằng header** (Buổi 9) | Chọn phiên bản qua header, server báo phiên bản đã chọn | Live: gửi `X-GitHub-Api-Version: 2022-11-28` → `x-github-api-version-selected: 2022-11-28` |
| 12 | **Mô hình lỗi nhất quán** | `404`/`422`… kèm JSON có link tài liệu | Live: `{"message":"Not Found","documentation_url":"https://docs.github.com/rest/repos/repos#get-a-repository","status":"404"}`; 381 operation khai báo `422` |

## 2. Anti-pattern và thiếu sót

Mỗi mục: hiện tượng (kèm số đo) → vì sao là vấn đề theo slide → hướng sửa.

### A1. Phân trang offset là mặc định, hợp đồng cursor không rõ ràng *(slide 15, 18)*
- **Hiện tượng:** 277 operation chỉ có `page`/`per_page`; chỉ **8** operation có `before`/`after`, và cả 8 đều đi kèm `page`. Live: `Link` của `GET /repos/pallets/flask/issues` chứa **cả** `after=Y3Vyc29y…` **lẫn** `page=2`, trong khi spec của endpoint này chỉ khai báo `page`/`per-page`; header `Link` ở đó cũng chỉ có `rel="next"`, không có `rel="last"`.
- **Vấn đề:** offset lệch trang khi dữ liệu thêm/xóa liên tục (danh sách issue, notification). Cursor có xuất hiện nhưng không được cam kết trong hợp đồng, nên client không biết nên dựa vào đâu.
- **Sửa:** chọn một cơ chế (cursor mờ, `next_page_token`), ghi vào spec, và để client chỉ đi theo `Link rel="next"`.

### A2. Hành động nhét vào URL, đặt tên và chọn method không thống nhất *(slide 11, 38)*
- **Hiện tượng:** 29 operation POST/PUT kết thúc bằng động từ: `POST …/actions/runs/{id}/rerun`, `POST …/cancel`, `POST …/approve`, `POST …/packages/…/restore`, `POST /credentials/revoke`, `PUT …/pulls/{n}/merge-async`, `PUT …/pulls/{n}/update-branch`. Không có path nào theo quy ước `…:action` (0/845).
- **Vấn đề:** cùng kiểu "hành động trên tài nguyên" nhưng lúc dùng `POST` lúc dùng `PUT`. `PUT` đáng lẽ để *thay thế* biểu diễn (idempotent), trong khi `merge` hay `update-branch` không thay thế gì. Client khó đoán hành vi, khó viết công cụ sinh code nhất quán.
- **Sửa:** `POST /pulls/{n}:merge`, `POST /runs/{id}:rerun` — mọi custom method dùng `POST` + cùng quy ước đặt tên; chỉ giữ `PUT` cho thay thế thật sự.

### A3. `202 Accepted` nhưng không có Operation resource dùng chung *(slide 12–13)*
- **Hiện tượng:** 41 operation trả `202` (vd `DELETE /orgs/{org}`, `POST /credentials/revoke`, `PUT …/pulls/{n}/merge-async`, `DELETE /user/codespaces/{name}`), nhưng **không có** path `/operations` nào; **17/41** response `202` không khai báo body; 24 cái còn lại có body nhưng mỗi endpoint một kiểu.
- **Vấn đề:** client không có một cơ chế chung "lấy operation id → poll → nhận kết quả/lỗi" như slide mô tả (`202 + operation ID`, `GET /operations/{id}`, trạng thái `running/succeeded/failed`, thời hạn lưu). Nếu ngắt kết nối giữa chừng thì không có id để quay lại hỏi.
- **Sửa:** mọi `202` trả `{id, status, …}` theo một schema Operation duy nhất kèm `Location: /operations/{id}`.

### A4. Không có Idempotency-Key cho request tạo mới *(slide 30)*
- **Hiện tượng:** trong 1.288 operation, **không tham số nào** liên quan `Idempotency` (0). Có 142 response `201` khai báo tạo tài nguyên mới (issue, comment, release…).
- **Vấn đề:** nếu `POST` bị timeout sau khi server đã tạo xong, client retry sẽ tạo bản sao (issue/comment trùng). Retry an toàn chỉ có thể làm với GET/PUT/DELETE.
- **Sửa:** nhận header `Idempotency-Key` ở các `POST` tạo mới, lưu kết quả theo key và thời hạn (xem [gateway.py](../webhook/gateway.py) trong bài webhook).
- **Giới hạn:** kết luận dựa trên spec; mình không kiểm tra hành vi thực tế vì cần token ghi.

### A5. Thiếu field mask, response phình to *(slide 9)*
- **Hiện tượng:** `GET /repos/pallets/flask` trả **86 trường, 6.175 byte**; `?fields=name` bị **bỏ qua** (vẫn trả đủ). Một issue có 35 trường và nhúng thêm `user` 19 trường; riêng `*_url` đã có 17 (6 ở issue + 11 ở user). Trong cả spec chỉ có **6** operation nhận `fields` — toàn bộ thuộc Projects v2.
- **Vấn đề:** tốn băng thông và làm chậm client khi chỉ cần vài trường; nhúng `user` là nhúng *toàn bộ*, không chọn lọc như slide 23 gợi ý.
- **Ghi chú công bằng:** GitHub giải quyết bằng GraphQL API riêng, nên đây là thiếu sót của REST chứ không phải bỏ quên; nhưng người dùng REST vẫn không có cách giảm payload.
- **Sửa:** `?fields=name,owner.login` (field mask), thông báo rõ cách xử lý trường không hợp lệ.

### A6. Phân cấp quá sâu, và đường dẫn của cùng một tài nguyên bị tách đôi *(slide 38)*
- **Hiện tượng:** tối đa **10 đoạn** và **5 tham số** trong một path; **132/845** path có ≥ 7 đoạn. Ví dụ `/repos/{owner}/{repo}/code-scanning/codeql/variant-analyses/{id}/repos/{repo_owner}/{repo_name}`. Comment của pull request bị tách đôi: liệt kê/tạo ở `…/pulls/{n}/comments` (GET, POST), nhưng đọc/sửa/xóa lại ở `…/pulls/comments/{comment_id}` (GET, PATCH, DELETE).
- **Vấn đề:** client phải nhớ cả chuỗi cha–con mới gọi được; thêm một cấp mới là phá cấu trúc URL.
- **Sửa:** chỉ lồng khi quan hệ thật sự cha–con. Việc đưa item lên cấp phẳng (`pulls/comments/{id}`) là hướng đúng, nhưng nên áp dụng nhất quán cho cả API thay vì lúc lồng lúc phẳng.

## 3. Nhận xét chung

GitHub áp dụng tốt các pattern **đọc và vận hành** (Link/ETag/304, rate-limit header, webhook có chữ ký và gửi lại, versioning bằng header). Các điểm yếu tập trung ở **quy ước nhất quán** (A2, A3) và **khả năng chịu lỗi ở phía ghi** (A4). Phần nhiều là hệ quả của việc API tồn tại hơn một thập kỷ và phải giữ tương thích ngược, nên đây là *đánh đổi* hơn là thiết kế sai hoàn toàn — đúng tinh thần slide 4: mỗi mẫu đều có cái giá của nó.

## 4. Cách kiểm chứng lại

```bash
H='-H Accept:application/vnd.github+json -H X-GitHub-Api-Version:2022-11-28 -A soa-homework'

# Pattern 3, 9, 10, 11 và A1: phân trang, rate-limit, ETag, phiên bản
curl -s -D - -o /dev/null $H "https://api.github.com/repos/pallets/flask/issues?per_page=2&state=all"

# Pattern 10: conditional request -> 304
ET=$(curl -s -D - -o /dev/null $H https://api.github.com/repos/pallets/flask | grep -i '^etag' | cut -d' ' -f2 | tr -d '\r')
curl -s -D - -o /dev/null $H -H "If-None-Match: $ET" https://api.github.com/repos/pallets/flask

# A5: ?fields bị bỏ qua, đếm trường
curl -s $H "https://api.github.com/repos/pallets/flask?fields=name" | python3 -c "import sys,json;print(len(json.load(sys.stdin)))"

# Pattern 12: mô hình lỗi
curl -s $H https://api.github.com/repos/pallets/khong-ton-tai

# Số liệu spec (pattern 1, 8; A1–A6)
curl -sL -o api.json https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json
python3 analyze_github_api.py api.json
```
