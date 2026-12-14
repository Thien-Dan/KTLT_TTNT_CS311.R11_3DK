# ADR-001: Tách router và service

- **Trạng thái:** áp dụng cho code mới. Nhóm 52 ghi lại dựa trên code hiện có.
- **Bối cảnh:** hầu hết router chỉ gọi service, nhưng vài router cũ vẫn truy vấn trực tiếp.
- **Quyết định:** đặt nghiệp vụ, truy vấn và commit trong service. Repository chỉ chứa truy vấn và không commit.
- **Hệ quả:** nhiều endpoint dùng chung được một service, và chỉ một nơi quyết định khi nào commit.
  Không bắt buộc sửa các router cũ. Xem CONV-005 và CONV-006.
