# Checklist review

Các câu hỏi cần xem khi review PR của repo mục tiêu. Checklist giúp định hướng, **không phải bằng
chứng**: chỉ báo lỗi khi code thay đổi cho thấy lỗi đó. Vi phạm quy ước phải dẫn mã trong
`CONVENTIONS.md`, không dẫn mã checklist.

## Bảo mật

- **CHK-SEC-01:** Endpoint đọc hoặc sửa dữ liệu riêng có lọc theo người dùng hiện tại, hoặc yêu cầu quyền admin không?
- **CHK-SEC-02:** Endpoint chỉ dành cho admin có dùng `Depends(require_admin)` không?
- **CHK-SEC-03:** Giá trị do người dùng nhập có bị ghép vào câu SQL, lệnh shell hoặc đường dẫn tệp không?
- **CHK-SEC-04:** Có khóa, mật khẩu hoặc token trong code, log hay response không?
- **CHK-SEC-05:** Code mới có dùng `eval`, `exec`, `pickle` hoặc `shell=True` với dữ liệu không tin cậy không?
- **CHK-SEC-06:** Token và mã bí mật có được tạo bằng `secrets`, chữ ký có được so sánh bằng `hmac.compare_digest` không?

## Logic

- **CHK-LOG-01:** Điều kiện ở đúng biên (bằng ngưỡng, 0, danh sách rỗng) có khớp với docstring và thông báo lỗi không?
- **CHK-LOG-02:** Giá trị có thể là `None` có được kiểm tra trước khi dùng không?
- **CHK-LOG-03:** Nơi gọi có khớp với chữ ký, kiểu trả về và kiểu thuộc tính (hàm hay property) ở tệp khác không?
- **CHK-LOG-04:** Tồn kho được giữ, trừ và trả lại có đúng thứ tự trong ADR-002 không?

## Hiệu năng

- **CHK-PERF-01:** Có truy vấn database trong vòng lặp, hoặc tải quan hệ (lazy load) cho từng phần tử không?
- **CHK-PERF-02:** Có tải cả bảng rồi mới lọc, đếm, tính tổng hoặc phân trang bằng Python không?
- **CHK-PERF-03:** Có vòng lặp lồng nhau mà dùng `dict` hoặc `set` là đủ không?

## Test

- **CHK-TEST-01:** Hàm hoặc endpoint mới có test trong cùng PR hoặc đã được test có sẵn bao phủ không?
- **CHK-TEST-02:** Nhánh mới, nhất là nhánh báo lỗi và giá trị biên, có được kiểm tra không?
- **CHK-TEST-03:** Đối tượng giả có đúng kiểu và giao diện như đối tượng thật không?

## API

- **CHK-API-01:** Thay đổi schema, đường dẫn hoặc mã trạng thái có làm hỏng client hiện có không?
- **CHK-API-02:** Dữ liệu trả về có lộ trường nội bộ, như `hashed_password` hoặc `secret`, không?
