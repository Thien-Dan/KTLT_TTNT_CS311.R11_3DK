# ADR-003: Lưu thời gian theo UTC

- **Trạng thái:** áp dụng cho code mới. Nhóm 52 ghi lại dựa trên code hiện có.
- **Bối cảnh:** các cột `DateTime` không lưu múi giờ. Code hiện dùng cả `datetime.utcnow()` và
  `datetime.now(timezone.utc)`.
- **Quyết định:** code mới dùng `datetime.now(timezone.utc)`. Khi ghi hoặc so sánh với cột không có múi
  giờ, được dùng `datetime.utcnow()`, hoặc thêm múi giờ cho giá trị của cột như `validate_gift_card`.
  Không dùng `datetime.now()` không có múi giờ.
- **Hệ quả:** không so sánh thứ tự (`<`, `>`) giữa thời gian có múi giờ và thời gian không có múi giờ,
  vì Python sẽ ném `TypeError`. Xem CONV-012.
