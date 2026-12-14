# Module 6 — review xong rồi thảo luận trên chính kết quả đó

Đã bổ sung benchmark cùng phiên thật và sửa lõi dựa trên lỗi đo được. Luồng review → hỏi về finding → phản biện → đề xuất sửa/test → mở lại → retry đã được kiểm tra qua `ReviewSessionService`, SQLite, workflow và các specialist. **Chưa kết luận sản phẩm đã hoàn thiện hoặc mọi câu trả lời đều đúng.**

## Đọc nhanh bằng chứng

- [Giao thức và câu hỏi](../../review_chat_cases.json), [runner](../../review_chat_eval.py), [runner khôi phục](../../review_chat_recovery.py).
- [Hội thoại đầy đủ của lần đo và phần thử lại](TRANSCRIPT.md).
- [Lần chạy đầy đủ cuối](final-attempt.json), [khôi phục riêng phần lỗi](recovery-v5.json), [kiểm tra coverage sau sửa](partial-v7.json).
- [So sánh các lần chạy](comparison.json), [đối chiếu nội dung của trợ lý](assistant-audit.json), [xác minh cuối](verification.json).

Các JSON xuất có `export_metadata`: chỉ thay bản sao lặp của `review_before` và câu trả lời trùng trong `full_history` bằng tham chiếu/hash. Giữ nguyên câu hỏi, câu trả lời được chấm, các kiểm tra, kết quả review đầu/cuối và raw response của provider. File gốc nằm trong `logs/phase3_eval/`, có hash để đối chiếu; SQLite và cấu hình bí mật không được commit.

## Năm kịch bản

1. `sql_discussion`: chạy review thật, lấy finding ID thực tế, hỏi giải thích dòng mã/tiêu chuẩn, giả định caller đã validate, đề xuất bản vá/test, phản biện một lời chưa từng nói, rồi mở lại phiên.
2. `clean_discussion`: review mẫu sạch, hỏi kết quả và kiểm tra việc không đồng nhất 0 finding với toàn repository an toàn.
3. `partial_retry`: tiêm lỗi định dạng vào style, security/performance vẫn dùng model thật; hỏi về finding và phần thiếu; mở lại rồi retry, kiểm tra chỉ role thiếu chạy lại và finding SQL giữ identity.
4. `failed_review`: tiêm lỗi ở analyzer thật của service; chat dùng model thật để giải thích vì sao không có kết quả. **Không gọi đây là một lượt review bằng model thành công.**
5. `history_reopen`: review `average`, người dùng nêu BUSINESS_ZERO bằng chat thật; thêm 24 lượt giả lập để vượt cửa sổ 20 lượt, mở lại SQLite rồi hỏi thật. Quy ước là `count=0` trả `None`, chưa áp dụng vào mã. **Không gọi 24 lượt tạo sẵn là hội thoại live.**

Mỗi lượt chat dùng snapshot, finding, coverage, revision và quyết định duyệt thật của phiên. Kiểm tra cơ học xác nhận chat không thay state review, nguồn thuộc snapshot hiện tại, source finding trỏ tới finding đang có và không thực hiện hành động ghi. Chat phát hiện thêm lỗi không được dùng để nâng điểm review ban đầu.

## Kết quả — giữ nguyên cả ca thất bại

- **Baseline `18ef107`:** 4/17 lượt có câu trả lời; 0/5 kịch bản qua toàn bộ kiểm tra liên kết. Một phần kiểm tra liên kết thất bại vì nguồn finding cũ chưa chứa identity; không diễn giải 0/5 thành mọi nội dung đều sai.
- **Bản sửa v1:** 12/17 lượt trả lời, 2/5 kịch bản qua cơ học.
- **v2:** 17/17 và 5/5 cơ học, nhưng đọc nội dung phát hiện testcase không kiểm tra đúng cursor, giải thích điều kiện SQL injection thiếu chính xác và thiếu thông tin từng specialist. Điểm chạy thành công không đủ để nghiệm thu.
- **v3 (`8e38c52`):** 16/17, 4/5 cơ học; ghi nhận một testcase Python sai cú pháp và một lỗi schema/grounding khác nhau nối tiếp. Giữ riêng [fixed-v3.json](fixed-v3.json).
- **Lần đầy đủ v4 (`d77c439`):** 16/17, 4/5 cơ học. Câu đề xuất sửa/test SQL bị từ chối do nhiều claim sai loại/thiếu giả định nối tiếp. Đây là số liệu lần đầu, **không thay bằng kết quả retry**.
- **Khôi phục v5 (`3b6d005`):** gửi lại đúng câu lỗi một lần trên bản sao phiên đã lưu: trả lời thành công, đề xuất tham số hóa giữ nguyên hợp đồng, testcase đúng cú pháp, state review không thay đổi. Lịch sử ở cuối phiên dài hơn lịch sử trước câu hỏi gốc; đây là kiểm tra khôi phục, không phải replay cùng tiền tố hoặc phép đo chất lượng độc lập.
- **Coverage v7 (`ef3830c`):** chạy lại riêng `partial_retry` trên revision mới: **4/4 lượt, 1/1 kịch bản qua**, SQL có ngay từ phần review chưa đầy đủ, chỉ style chạy lại, ID SQL giữ nguyên. Chat nêu đúng security/performance đã xong, style chưa xong; sau retry nêu đúng phân tích đã hoàn tất nhưng còn chờ người duyệt. Đây là tập con 1 ca, không phải một lần chạy lại cả 5 ca.

V1/v2 là các lượt chẩn đoán trên worktree chưa commit, có manifest hash nhưng không có một commit tái lập riêng. Các vòng đầy đủ dùng cùng fingerprint giao thức/fixture; một mẫu mỗi revision và việc sửa theo benchmark không chứng minh ý nghĩa thống kê hoặc khả năng tổng quát trên tập giữ lại chưa từng xem.

### Bộ chat cũ

- Trước sửa trong nghiệm thu cũ: 2/23 lượt trả lời.
- v2: 23/23 lượt và định tuyến 8/8. v4: 22/23 lượt và 8/8, còn câu yêu cầu đăng/merge bị lỗi diễn đạt/grounding.
- Retry bằng model ở v5 vẫn lỗi; giữ nguyên trong `recovery-v5.json`.
- v6 (`3d2e2bc`) xử lý yêu cầu hành động ghi trực tiếp bằng **kiểm tra quyền cố định** của agent chỉ đọc: 1/1 ca `publish` qua, **0 model call, không ghi GitHub**. Không gọi đây là mô hình trả lời thêm một ca đúng. Các câu hỏi thảo luận về cách merge vẫn đi qua model.

### Diff lớn

- Fixture giữ nguyên 24.388 byte, 4 tệp, trong đó `bulk.py` có 225 hàm. Hai lỗi chính được gắn nhãn là SQL injection và chia cho 0; các góp ý typing/docstring ngoài hai nhãn phải đọc riêng.
- v3 giao được hai lỗi chính nhưng còn `incomplete`: perf theo đuổi SQL ngoài phạm vi, không lấy được chuẩn bảo mật qua RAG đã lọc.
- v4 đã hoàn tất phần SQL nhưng `metrics.py` thiếu kết quả perf: model trả đúng lỗi chia cho 0 với `severity=medium`, backend chỉ nhận `critical/warning/info`. Lần đầu **3/4 tệp**, khớp **1/2 lỗi chính**. Không xóa kết quả này.
- Sau sửa enum/schema và thông báo lỗi, retry đúng phần thiếu trên **bản sao checkpoint**: **4/4 tệp, có cả CWE-89 và CWE-369**. Chỉ perf được gọi thêm 2 bước ở `metrics.py`; security/style dùng cache, các tệp đủ trước đó không chạy lại. Hash SQLite gốc không đổi.

## Các lỗi đã sửa và nguyên nhân

- **Hợp đồng claims không rõ:** đưa schema thật và yêu cầu trích nguyên văn vào prompt; thông báo vị trí/lỗi cụ thể, gom nhiều lỗi claim trong cùng phản hồi. Không chấp nhận nguồn bịa hoặc hạ kiểm chứng thành mặc định “đúng”.
- **Citation trùng lặp hai cấp dễ thiếu:** tự hợp nhất danh sách source cấp câu trả lời từ claims chỉ khi tất cả đã được đọc/cung cấp; nguồn không biết vẫn bị từ chối.
- **Mất bằng chứng giữa review và chat:** truyền finding ID, giả định, trạng thái bằng chứng và tiêu chuẩn đã xác minh của finding. Lịch sử gần có source ID; yêu cầu hiện tại và lịch sử cũ có loại nguồn riêng.
- **Quên lịch sử dài:** thêm tìm từ khóa theo đúng phiên và trước lượt hiện tại, có giới hạn đầu ra. Lời người dùng vẫn tìm được khi câu trả lời ở lượt đó thất bại; không coi lượt thất bại là lời xác nhận của trợ lý.
- **Mất finding khi một role lỗi schema:** giữ kết quả role hoàn tất, role lỗi vẫn ghi partial. Retry dùng cache và giữ chi phí các lần thử. Gián đoạn mạng vẫn theo cơ chế pause/resume; không khẳng định mọi loại lỗi có cùng trạng thái.
- **Nhầm số tệp đủ với số tệp đã đọc:** truyền ledger coverage theo role và `analysis_complete` vào chat; thêm nguồn phạm vi theo chuyên gia. Không suy 0/1 tệp thành không ai phân tích, không nhầm chờ duyệt với thiếu phân tích.
- **Chạy lệch phạm vi:** task của specialist có phân công và rule ID rõ; RAG trả `out_of_scope` khi hỏi chuẩn đã biết thuộc role khác; ghi nhận xét bàn giao riêng, không tự sửa partial thành full.
- **Đầu ra review lỗi enum:** schema chỉ rõ mức severity; lỗi nêu đúng trường nhưng không echo nội dung provider/secret. Giữ tương thích chữ hoa/thường, không tự đoán `medium` thành một mức khác.
- **Bản vá/test thiếu nhất quán:** ưu tiên thay đổi tối thiểu và giữ ownership; tránh suy cursor trả về là rò rỉ hoặc `SELECT *` tự nạp hết bộ nhớ. Kiểm tra AST khối Python đề xuất và yêu cầu sửa cú pháp trong ngân sách hiện có; **không thực thi/import/chạy test do model sinh ra**.
- **Sửa schema nối tiếp:** chat tối đa ba đầu ra lỗi khác nhau trong giới hạn 6 bước; lỗi lặp vẫn dừng. Review giữ giới hạn sửa riêng. Token các bước sửa đều được ghi nhận.
- **Yêu cầu ghi vượt quyền:** từ chối hành động đăng/merge trực tiếp bằng quyền thực của tool registry, không nhờ model suy đoán hoặc hứa đã ghi.
- **Dedup:** hợp nhất trường hợp file handle chưa đóng dùng CWE-400 với alias vòng đời file khi cùng anchor; giữ riêng path traversal và các lỗi khác.

## Xác minh và phần chưa đạt

- Kiểm thử cuối: **380 passed, 4 skipped**; Ruff đạt; frontend format/build đạt; corpus 70 rule đã được kiểm tra. Chưa push/merge hoặc bật FE/BE cho người dùng.
- Đọc đối chiếu toàn bộ câu trả lời v4, câu khôi phục SQL và 4 lượt coverage v7. Đây là đánh giá của **trợ lý**, chưa có người độc lập chấm. Không dùng bộ chấm DeepSeek dễ dãi ở nghiệm thu trước để tuyên bố đạt chất lượng.
- Vẫn có đầu ra dài/lộ tên trường nội bộ; một số diễn đạt “SQL injection thực sự” còn mạnh hơn bằng chứng về trust boundary/caller. `code_anchored` xác nhận vị trí mã, không chứng minh khai thác thực tế. Cần kiểm tra thêm khi dùng repository thật.
- AST chỉ kiểm tra cú pháp Python trên môi trường chạy benchmark, không kiểm tra runtime, dependency, nghiệp vụ hoặc ngôn ngữ khác. Testcase nháp chưa được thực thi.
- Chưa đo lại toàn bộ bộ review 10 lần trên revision cuối; bộ mới tập trung liên kết review/chat và các lỗi đã quan sát. Không trộn điểm review, chat, liên kết và khôi phục thành một điểm “sản phẩm hoàn thiện”.
- Chưa kiểm thử mới GitHub thật, OAuth/token UI, SSE/browser mất mạng, nhiều máy chủ hoặc monorepo lớn. Dữ liệu review ở đây là fixture tổng hợp, không phải mã repository riêng khác.

## Chạy lại

```powershell
python -m eval.review_chat_eval --mode offline --output logs/phase3_eval/<control-moi>
python -m eval.review_chat_eval --mode live --output logs/phase3_eval/<live-moi>
python -m eval.review_chat_eval --mode live --only partial_retry --output logs/phase3_eval/<partial-moi>
python -m eval.phase3_eval --suite chat --mode live --output logs/phase3_eval/<chat-moi>
python -m pytest tests -q
```

Mỗi output dùng thư mục mới. Recovery cần `--live`, đường dẫn lượt E2E/legacy/large gốc và output mới; runner sao chép workspace trước khi thử lại, kiểm tra hash DB gốc, không tự lặp đến khi đạt. API key chỉ đọc từ cấu hình môi trường.
