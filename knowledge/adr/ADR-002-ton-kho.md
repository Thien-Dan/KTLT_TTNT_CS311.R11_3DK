# ADR-002: Giữ tồn kho khi checkout, trừ khi xác nhận đơn

- **Trạng thái:** đang áp dụng. Nhóm 52 ghi lại dựa trên code hiện có.
- **Bối cảnh:** không được bán cùng một sản phẩm cho hai đơn khi đơn đầu chưa được xác nhận.
- **Quyết định:**
  - Checkout gọi `reserve_stock(..., commit=False)`, chỉ tăng `reserved`.
  - Khi đơn chuyển sang `CONFIRMED`, `deduct_stock` giảm cả `quantity` và `reserved`.
  - Khi hủy đơn đang ở trạng thái `PENDING`, `release_stock` giảm `reserved`.
- **Hệ quả:** `available = quantity - reserved`. Không trừ `quantity` khi checkout, vì lúc xác nhận sẽ
  trừ lần nữa.
