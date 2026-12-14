# Bộ ca thử sơ lược cho Code Review Agent

Ba PR giả lập thuộc cùng một repo đặt chỗ Python. Mỗi thư mục có `change.patch` để đưa vào agent
và `truth.yaml` để người chấm dùng riêng. Đáp án dùng cú pháp JSON hợp lệ trong YAML nên bộ test
đọc được bằng thư viện chuẩn Python. Các PR là tình huống độc lập, có thể xem diff bằng cách mở
tệp `change.patch` tương ứng.

| Use case | Input | Kỳ vọng |
|---|---|---|
| UC-01 | PILOT-01, biên vừa đủ chỗ | Finding logic ở dòng 3. Finding vào dòng ngữ cảnh hoặc sai phía bị loại. |
| UC-01 | PILOT-03, refactor sạch | Điều kiện biên giữ nguyên, đáp án rỗng. |
| UC-02 | PILOT-02, danh sách mặc định | Dùng quy tắc `GoogleStyle:2.12` đã tra cứu. Mã bịa hoặc mã tồn tại nhưng chưa truy xuất bị loại. |
| UC-04 | Hai nhánh cùng báo lỗi PILOT-02 | Chỉ còn một finding, giữ dấu vết cả hai nhánh. |
| UC-05 | Diff sinh từ 32 tệp và một lockfile | Giữ tiến trình trong SQLite qua một hoặc hai lần mở lại, mỗi tệp nguồn chỉ phân tích một lần. |
| UC-07 | Duyệt, sửa rồi duyệt, hoặc từ chối finding PILOT-02 | Không đăng trước duyệt. Sau duyệt chỉ gửi nội dung hợp lệ đã được người duyệt chọn. |

Chạy từ thư mục gốc của repo:

```powershell
python -m pytest tests/workflow/test_pilot_use_cases.py -q
```

Bộ test dùng đầu ra giả lập, GitHub mock và DB tạm. Nó kiểm tra hợp đồng của workflow,
chưa đo precision/recall của mô hình. Ca UC-02 dùng quy tắc mẫu có sẵn trong RAG và ca UC-04
kiểm tra bộ gộp hiện tại. Ba PR là bộ khởi đầu cho yêu cầu tối thiểu 15 PR có lỗi và 5 PR sạch.
