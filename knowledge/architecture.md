# Kiến trúc repo mục tiêu

Mô tả `Amandela1/fastapi-ecommerce-api` ở commit `be4fb1e`, do nhóm 52 viết sau khi đọc code.

```
routers  → services → models → database (SQLAlchemy, SQLite hoặc PostgreSQL)
              ├→ repositories, domain (chỉ một số chức năng dùng)
              └→ integrations, webhook, email
schemas: dữ liệu vào và ra của API (Pydantic)
```

| Thư mục | Vai trò |
|---|---|
| `app/routers/` | Nhận request, kiểm tra đăng nhập và quyền, gọi service |
| `app/services/` | Xử lý nghiệp vụ, truy vấn, commit và ném `HTTPException` |
| `app/repositories/` | Các truy vấn dùng lại |
| `app/domain/` | Tính giá, khuyến mãi, chống gian lận và giao hàng |
| `app/models/`, `app/schemas/` | Bảng dữ liệu và dữ liệu vào, ra của API |
| `app/core/`, `app/utils/` | Hằng số, sự kiện, quyền và hàm dùng chung |

- `get_db_user` lấy người dùng đang đăng nhập. `require_admin` chỉ cho admin đi tiếp.
- Nhiều service dùng `user_id` để giới hạn dữ liệu theo chủ sở hữu. Ví dụ, `get_order(db, order_id)`
  không kiểm tra chủ sở hữu nếu thiếu `user_id`.
- `Inventory.available` và `Inventory.is_low_stock` là property, không phải hàm.

## Module trọng yếu

| Module | Lý do |
|---|---|
| `app/services/order.py` | Checkout, thanh toán, hoàn tiền |
| `app/services/inventory.py` | Giữ, trừ và trả lại tồn kho |
| `app/services/auth.py`, `app/routers/auth.py` | Đăng nhập và token |
| `app/services/gift_card.py`, `loyalty.py`, `discount.py` | Giá trị quy đổi thành tiền |
| `app/services/webhook.py` | Gửi dữ liệu ra ngoài, ký bằng secret |
| `migrations/` | Cấu trúc database |

Các quyết định thiết kế nằm trong `adr/`.
