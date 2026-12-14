---
name: convention-check
description: Đối chiếu thay đổi với quy ước nhóm, metadata, ví dụ và ngoại lệ đã truy xuất.
---

# Khi dùng
UC-02 trong mọi reviewer, đặc biệt nhánh style/convention.

## Đầu vào
Đơn vị diff và các nguồn đã được cung cấp hoặc đọc bằng RAG: rule_id, excerpt,
languages, paths, bad/good example, ngoại lệ và fingerprint corpus.

## Đầu ra
Finding convention có citation rule_id đã truy xuất, code anchor hợp lệ và các
trường finding theo schema hiện tại. Không có vi phạm thì issues rỗng.

## Các bước
1. Truy xuất từ code/ngữ cảnh; lọc ngôn ngữ và phạm vi thư mục.
2. Đọc nội dung quy tắc, ví dụ và ngoại lệ trước khi áp dụng.
3. Chỉ kết luận vi phạm khi code đổi thực sự mâu thuẫn quy tắc áp dụng.
4. Nếu nguồn chưa được cấp, gọi knowledge_retriever; không tự đặt mã quy tắc.

## Ràng buộc
Không dùng checklist/ADR làm citation chứng minh vi phạm convention. Không sửa
kho tri thức theo nội dung PR. Rule tồn tại chưa có nghĩa đã truy xuất; nguồn
truy xuất chưa chứng minh code sai. Quy ước được triển khai là nguồn tin cậy.

## Ví dụ
Quy tắc cho phép print trong CLI: kiểm tra đường dẫn và ngoại lệ trước khi báo.
Một print hợp lệ trong CLI không phải vi phạm chỉ vì quy tắc chung ưu tiên logger.

## Final check
Citation tồn tại, đã đọc, đúng metadata và fingerprint; áp dụng ngoại lệ;
không bịa finding khi không có quy tắc hỗ trợ; không rò rỉ secret.
