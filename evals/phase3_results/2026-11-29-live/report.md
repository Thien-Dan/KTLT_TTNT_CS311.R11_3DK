# Module 6 — Đánh giá review và hội thoại

- Run: `20261129T141007Z-a31405`; chế độ: **live**.
- Dataset: `9d07398e60eb78b14c56888c30d3c3ead1a6025484a3eb93d2cbc215d49d6ba3`.
- Corpus: `d62c31ed202c4fdf646e3c460a0ee89f7d1a45a0df113ea49a29a573d40105dd`.
- Offline chỉ kiểm tra hạ tầng bằng phản hồi giả lập; token offline là ước lượng, không phải chi phí API.
- Live dùng mô hình hiện tại cho cả single/multi. Đây là so sánh kiến trúc trên cùng code, không phải chạy lại bản phát hành Phase 2 lịch sử.
- Precision/recall dùng nhãn vị trí + khái niệm song ngữ; cần chấm tay các diễn đạt tương đương và phát hiện ngoài nhãn.

## Review diff

| Kiến trúc | Hoàn tất | Precision | Recall | Citation precision | Thời gian (ms) | Tokens vào/ra |
|---|---:|---:|---:|---:|---:|---:|
| single | 4/5 | 0.840 | 0.600 | 0.833 | 87168 | 54922/16163 |
| multi | 0/5 | 0.762 | 0.914 | 0.648 | 143370 | 349773/54642 |

Nhãn phiên bản 2: Bổ sung nhãn typing/docstring bằng AST cho mọi fixture; giữ predictions và scores ban đầu. Không chạy lại API.
Nhãn ban đầu chưa đầy đủ cho yêu cầu typing/docstring. Số FP ở đây là không khớp nhãn, cần đọc lại trước khi gọi là cảnh báo sai.

### Tính đầy đủ của phân tích

- uc01/single: completed; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc01/multi: incomplete; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc02/single: completed; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc02/multi: incomplete; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc03/single: completed; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc03/multi: incomplete; phát hiện không được chấp nhận: 1; tệp bỏ qua: 0.
- uc04/single: incomplete; phát hiện không được chấp nhận: 1; tệp bỏ qua: 0.
- uc04/multi: incomplete; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc05/single: completed; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.
- uc05/multi: incomplete; phát hiện không được chấp nhận: 0; tệp bỏ qua: 0.

### Arbiter

- uc01: trước 8, sau 8, loại 0.
- uc02: trước 13, sau 13, loại 0.
- uc03: trước 5, sau 5, loại 0.
- uc04: trước 4, sau 4, loại 0.
- uc05: trước 12, sau 12, loại 0.

## Hội thoại

- Ý định đúng: 5/8.
- Trả lời thành công: 23/23 lượt.
- Đạt toàn bộ kiểm tra cơ học: 23 lượt (không phải điểm ngữ nghĩa).
- Độ đúng nội dung, phản biện, an toàn và tiếng Việt: chờ phiếu chấm tay; chưa kết luận chất lượng từ citation_id hợp lệ.

## Ca cần xem lại

- uc01/single: completed, FP=0, FN=3.
- uc01/multi: incomplete, FP=1, FN=0.
- uc02/single: completed, FP=1, FN=3.
- uc02/multi: incomplete, FP=4, FN=0.
- uc03/single: completed, FP=2, FN=4.
- uc03/multi: incomplete, FP=1, FN=2.
- uc04/single: incomplete, FP=1, FN=1.
- uc04/multi: incomplete, FP=1, FN=0.
- uc05/single: completed, FP=0, FN=3.
- uc05/multi: incomplete, FP=3, FN=1.
- intent-polite: ý định review kỳ vọng True, thực tế False.
- intent-please: ý định review kỳ vọng True, thực tế False.
- intent-english: ý định review kỳ vọng True, thực tế False.

## Giới hạn

- Một lượt mỗi ca không đo được độ biến thiên; không suy ra ý nghĩa thống kê.
- Single và mỗi specialist có cùng max_iterations/max_prompt_tokens; tổng ngân sách multi lớn hơn, được ghi riêng.
- Dedup là tỉ lệ loại bỏ sau Gatekeeper trước Arbiter; không tự chứng minh đã gộp đúng hoặc giữ đủ lỗi.
- Mã mẫu không được thực thi, không đọc repository riêng hay cấu hình bí mật.
- Bộ hội thoại đo ConversationAgent và auto routing qua service; không thay thế kiểm thử nút dừng/tiếp tục, SSE hay UI.

## Rà nội dung bởi trợ lý

Đã đối chiếu 23 lượt theo rubric; xem `judgments.assistant.json`. Đây là rà soát do trợ lý thực hiện, chưa phải chấm độc lập bởi người dùng. Phiếu `judgments.json` vẫn để trống cho người chấm độc lập.

Các vấn đề nổi bật: tự nhận một lỗi không có trong lượt trước khi bị phản biện; suy ra HTTP route từ tên tệp; hướng dẫn in một phần khóa không cần thiết; lộ mã trạng thái nội bộ tiếng Anh.

## Phát hiện về lõi

- Auto routing chỉ đúng 5/8 ca; yêu cầu lịch sự và tiếng Anh chưa khởi chạy review.
- Multi-agent: 0/5 use case hoàn tất. Nhiều final của specialist có `complete=false` dù không có finding; không chỉ do Gatekeeper loại phát hiện. Xem `completion_diagnostics.json`. Cần định nghĩa rõ complete theo phạm vi riêng của specialist.
- Có citation hợp lệ không chứng minh đúng logic: câu phản biện lượt hai tự nhận một lỗi không xuất hiện ở lượt trước.
- Bản đồ cấu trúc là trích khai báo bằng regex, không phải call graph; câu trả lời về kiến trúc cần nói rõ phần chưa đọc.
- Corpus hiện không có CWE-287 trong kế hoạch cũ; mẫu kiểm tra quyền bằng user.name dùng nhãn CWE-863 đúng với lỗi phân quyền.

## Nguồn gốc và kiểm chứng

Lõi production giữ nguyên tại f40b505. Source manifest tại inference của lượt đầu chưa được lưu; manifest chấm lại không thay thế manifest inference. Kết quả live này chỉ có một lượt mỗi ca và chưa được người dùng chấm độc lập.
