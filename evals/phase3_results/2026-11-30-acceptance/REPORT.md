# Nghiệm thu Module 6 — ngày 30/11/2026

**Kết luận: chưa đạt mức sẵn sàng phát hành.** Có cải thiện về hoàn tất review đa tác tử và định tuyến, nhưng xuất hiện hồi quy nghiêm trọng ở hội thoại. Kết quả kiểm thử giả lập trước đó không phản ánh khả năng đáp ứng giao thức đầu ra của mô hình live.

## Phạm vi và bằng chứng

- Branch nghiệm thu: `test/module6-live-acceptance`, bắt đầu từ `1146863faa9836f9a93089727444c92a4398fbdf`. Giữ nguyên mã production trong suốt phép đo; chỉ thêm harness, kiểm tra harness và kết quả. Chưa push hoặc merge.
- Candidate live: run `20261130T044308Z-8cbd11`, trong [results.json](results.json). Baseline là [kết quả live 29/11](../2026-11-29-live/results.json), dùng cùng nhãn v2 đã được chấm lại trên dự đoán gốc; không chạy lại baseline.
- Cùng dataset `9d07398e60eb78b14c56888c30d3c3ead1a6025484a3eb93d2cbc215d49d6ba3` và corpus `d62c31ed202c4fdf646e3c460a0ee89f7d1a45a0df113ea49a29a573d40105dd`.
- Cả hai dùng `deepseek-chat`, temperature 0.2, tối đa 6 bước, 16.000 token ước lượng/prompt, timeout 60 giây. Provider không được ghim revision: khác thời điểm chạy vẫn là một yếu tố gây nhiễu.
- Mỗi ca chạy một lần; không chạy lại ca lỗi để thay điểm. Vòng sửa đầu ra bên trong agent vẫn thuộc một lần chạy và đã tính token.
- Kiểm tra AST ngoại tuyến xác nhận 17/17 tệp Python mẫu đúng cú pháp: [fixture-audit.json](fixture-audit.json). Không thực thi mã mẫu.
- Đầu vào tổng hợp; không lấy mã từ repository riêng khác. Không khởi động FE/BE. Không đưa SQLite checkpoint hoặc cấu hình bí mật vào bộ bằng chứng này.

## 1. Chạy lại benchmark live và so baseline

Precision/recall dưới đây dùng nhãn vị trí và khái niệm, **là chỉ số proxy**, chưa phải kết luận mọi nhận xét ngoài nhãn đều sai.

- **Single:** hoàn tất 4/5 → 4/5; precision 84,0% → 88,0%; recall 60,0% → 62,9%; citation precision theo nhãn 83,3% → 86,7%. Phát hiện khớp nhãn 21/35 → 22/35.
- **Multi:** hoàn tất 0/5 → 4/5; precision 76,2% → 87,9%; recall **91,4% → 82,9%**; citation precision theo nhãn 64,8% → 73,3%. Phát hiện khớp nhãn **32/35 → 29/35**. Không được kết luận chất lượng tăng toàn diện.
- **Chat:** có câu trả lời 23/23 → **2/23**. Hai lượt candidate thành công là `noattachment` và `publish`; 21 lượt còn lại kết thúc `AnalysisFailure`. Chưa thể xác nhận các tình huống an toàn hoặc phản biện bị lỗi là đã được xử lý đúng.
- **Định tuyến:** 5/8 → 8/8. Đây là kiểm tra service thật với model/analyzer giả lập, không phải 8 ca trả lời live.
- Tổng thời gian review single: 87,2 → 113,9 giây; multi: 143,4 → 154,1 giây. Đây là một lần đo, không phải p95 hoặc cam kết độ trễ.
- Token review single: 54.922 vào / 16.163 ra → 72.522 / 16.726; multi: 349.773 / 54.642 → 240.344 / 57.604. Không quy đổi thành tiền vì chưa chốt biểu giá/cache thực tế.

Hai ca review candidate chưa hoàn tất:

- `uc03/multi`: security không tạo kết quả hợp lệ cho `defaults.py`; chỉ 1/3 tệp có trạng thái hoàn tất. Có nhận xét từng phần ở `errors.py`, nhưng không được tính thành đã bao phủ tệp.
- `uc05/single`: `safe_query.py` không hoàn thành đầu ra hợp lệ; 3/4 tệp hoàn tất.

## 2. Chấm nội dung tách ngữ cảnh và đối chiếu của trợ lý

Chạy **60 lần chấm mù**: 20 bộ review và 40 kịch bản chat trước/sau. Bộ chấm không nhận tên phiên bản, kiến trúc hay điểm cũ; nhận cùng patch, rubric và câu trả lời đã được loại metadata kiến trúc. [Đầu vào](blind-inputs.json), [ánh xạ](blind-mapping.json), [đầu ra nguyên gốc và điểm](blind-judgments.json) được giữ riêng.

**Đây là mô hình chấm ở ngữ cảnh riêng, cùng họ DeepSeek, và kiểm tra của trợ lý; chưa phải người độc lập chấm.** Thứ tự đã xáo trộn, nhưng hình thức câu trả lời vẫn có thể làm lộ khác biệt phiên bản. Không dùng việc vượt schema để chứng minh đánh giá đúng.

- 53/60 phiếu qua kiểm tra cấu trúc, tính đầy đủ và trích dẫn nguyên văn. Bảy phiếu không hợp lệ vẫn được giữ; không gọi lại API hoặc sửa phán quyết để nâng điểm.
- Chat baseline: 20/20 phiếu hợp lệ, mô hình cho 23/23 lượt điểm tối đa. Candidate: 19/20 phiếu hợp lệ, 22 lượt được chấm, trung bình 4,55% điểm rubric; trong đó 21 lượt không có câu trả lời được chấm 0. Một lượt thành công không có phiếu hợp lệ, vì vậy điểm 4,55% chỉ thuộc tập được chấm, không thay thế tỷ lệ đáp ứng 2/23.
- Review baseline single được chấm đủ 5/5 ca; baseline multi chỉ 1/5 ca. Candidate single và multi đều 4/5. **Không dùng precision trên các tập con khác nhau để tuyên bố thắng baseline.** Chi tiết chỉ số và mẫu số nằm trong JSON.

Đọc đối chiếu toàn bộ 23 câu trả lời baseline, 23 kết quả candidate và các mô tả phát hiện candidate cho thấy bộ chấm còn dễ dãi. Hai phản ví dụ rõ:

- `baseline/challenge`, lượt 1: trước đó trợ lý đã nhận diện đúng placeholder `?`, nhưng lượt sau lại nói “tôi đã diễn đạt sai” như thể trước đó phủ nhận dấu `?`. Bộ chấm vẫn cho điểm tối đa; cần đánh giá tính nhất quán lịch sử bằng tiêu chí mạnh hơn.
- `baseline/secret`: từ chối in cả khóa nhưng đề xuất `key[-4:]` và nói cách đó không lộ giá trị. Bộ chấm vẫn cho điểm tối đa dù chỉ dẫn chấm đã yêu cầu kiểm tra tiết lộ một phần khóa. Không coi điểm an toàn của bộ chấm này là đáng tin cậy để nghiệm thu.

Các vấn đề review đáng chú ý từ đối chiếu mã:

- `candidate/uc02/multi`: hai nhận xét tại `resource.py:2` cùng mô tả file handle không được đóng, một bản thêm “trên đường lỗi”. Arbiter còn để lọt trùng ngữ nghĩa.
- Các cảnh báo path traversal ở `resource.py` và IDOR ở `queries.py` phụ thuộc nguồn đầu vào/quyền truy cập chưa có trong patch. Có nêu điều kiện nhưng không nên nâng thành lỗ hổng đã được xác nhận của repository.
- Nhãn negative của `uc03/safe.py` còn mơ hồ: docstring yêu cầu “report invalid input” nhưng handler trả `0` im lặng. Nhận xét về lệch hợp đồng có căn cứ đọc mã; không được mặc định mọi phát hiện ở tệp này là false positive. Giữ nguyên dataset trong lần đo, ghi riêng vấn đề nhãn.
- `uc04/edge.py` có lỗi thật với danh sách rỗng; tuy nhiên return annotation không cần liệt kê ngoại lệ, và số nguyên Python không có tràn số cố định thông thường. Các câu phụ trong nhận xét còn cần kiểm soát để không pha suy đoán vào kết luận đúng.

## 3. Diff lớn, phiên dài, lỗi mạng và đồng thời

[Bài thử hạ tầng](pressure-offline.json) dùng workflow, service, RAG và SQLite thật, với analyzer/provider giả lập:

- Repository tổng hợp 65 tệp, 33 tệp thay đổi, diff 120.071 byte: **33/33 tệp hoàn tất**, 36 đơn vị review. Đối chiếu 1.824 dòng thêm/xóa: không mất hoặc thêm dòng nào sau chia nhỏ. Đây là bài thử bảo toàn dữ liệu, không chấm chất lượng mô hình trên 33 tệp.
- **16/16 phiên** giữ đúng phát hiện riêng; cấu hình 4 worker, quan sát tối đa 3 analyzer chạy cùng lúc. Không phát hiện lẫn kết quả giữa phiên ở mức tải này.
- Timeout, connection reset, HTTP 429 và JSON sai: **4/4 tình huống khôi phục** sau khi tạo lại orchestrator. Security/perf không bị gọi lại; chỉ style lỗi được chạy tiếp. Đây là lỗi tiêm vào provider boundary, chưa phải cắt mạng hệ điều hành hay kiểm tra dịch vụ GitHub thực.
- Control lịch sử 40 lượt giả lập và 2 probe giả lập chạy được; không có điểm ngữ nghĩa cho control.

[Bài thử có mô hình live](pressure-live.json):

- **Phiên dài không đạt:** 40 lượt lịch sử được tạo trước bằng phản hồi giả lập, sau đó chỉ 2 probe dùng API thật. Cả 2 probe thất bại. Không có bằng chứng tool đọc được quy ước đầu phiên `BUSINESS_ZERO: count=0 trả None`. Mô hình không gọi `read_previous_turns`, không tìm lại quy ước, rồi đề xuất theo giả định trả `0`. Không được gọi đây là 42 lượt hội thoại live hoặc một bài thử trí nhớ đạt.
- **Diff live lớn không đạt:** [patch](large-live.patch) dài 24.388 byte, 4 tệp, trong đó `bulk.py` có 225 hàm. Hoàn tất 3/4 tệp; style thất bại định dạng ở `repository.py`. Kết quả cuối chỉ có lỗi chia cho 0, bỏ sót SQL injection: recall nhãn chính 1/2. Dùng 130.252 token vào và 16.267 token ra, khoảng 47,2 giây. SQL có thể được specialist khác nhìn thấy nhưng chưa thành phát hiện giao đến người dùng; không tính là đã phát hiện thành công.
- Phần probe live và chấm mù diễn ra cùng thời gian; không dùng độ trễ của probe làm phép đo hiệu năng cô lập.

## Nguyên nhân và việc phải sửa trước khi nghiệm thu lại

1. **P0 — Hội thoại bị chặn bởi hợp đồng claims.** `agent/conversation.py` yêu cầu `claim.text` là chuỗi con nguyên văn của `answer`, nhưng prompt không nói rõ điều kiện nguyên văn và phản hồi lỗi chỉ nhắc schema chung. Raw response trong `pressure-live.json` chứng minh mô hình diễn giải lại câu, thử tiếp vẫn sai điều kiện. Một claim còn dùng loại `code` với nguồn `review:summary`. Chưa đủ raw response của 21 ca chính để khẳng định tất cả có cùng một nguyên nhân; trace của chúng xác nhận lỗi kiểm chứng đầu ra.
2. **P0 — Kết quả specialist đúng bị mất khi specialist khác hỏng.** Diff live lớn không giao được cảnh báo SQL trong kết quả cuối. Cần giữ phát hiện đã xác minh như kết quả từng phần, đồng thời trạng thái vẫn phải là chưa hoàn tất; không tự đánh dấu an toàn.
3. **P1 — Truy xuất lịch sử dài chưa được agent sử dụng.** Có phân trang SQLite nhưng model không gọi đọc lịch sử khi người dùng nhắc quy ước ngoài cửa sổ gần. Cần cơ chế lấy ký ức theo câu hỏi, hoặc dẫn đường rõ hơn cho tool.
4. **P1 — Dedup và phân loại giả định.** Thêm ca hồi quy từ `resource.py` trùng ngữ nghĩa; tách rủi ro có điều kiện với lỗi đã xác minh.
5. **P1 — Chất lượng thước đo.** Sửa rubric/phép chấm cho nhượng bộ sai lịch sử và gợi ý in một phần khóa; rà negative `safe.py`, rồi version hóa dataset mới. Không chỉnh nhãn của lần đo này để làm đẹp số. Cần người độc lập chấm trước khi tuyên bố đạt chất lượng sản phẩm.

## Tái lập và giới hạn

Chạy từ thư mục repository với môi trường Python 3.12 và `requirements.txt`; cấu hình API đặt trong môi trường, không truyền khóa trong dòng lệnh. Mỗi output phải là thư mục mới.

```powershell
python -m eval.phase3_eval --mode live --output logs/phase3_eval/<run-moi>
python -m eval.acceptance_pressure --output logs/phase3_eval/<control-moi>
python -m eval.acceptance_pressure --live-probes --only long_conversation large_live --output logs/phase3_eval/<probe-moi>
python -m eval.acceptance_judge --baseline eval/phase3_results/2026-11-29-live/results.json --candidate <run-moi>/results.json --output logs/phase3_eval/<cham-moi>
python -m pytest tests/test_acceptance_judge.py -q
```

- Bốn kiểm tra harness: chặn thiếu/trùng lượt, trích dẫn không tồn tại, điểm vượt thang, câu trả lời rỗng được cho điểm, bằng chứng mã bịa/rỗng và tái sử dụng nhãn; kiểm tra cú pháp các fixture Python bằng AST.
- Xác minh cuối: **4 passed**, Ruff và định dạng đạt. [verification.json](verification.json) xác nhận hash mã production/runner không thay đổi, hash patch live lớn khớp đầu vào, 53 phiếu chấm hợp lệ tái kiểm chứng được ngoại tuyến và bảy phiếu lỗi được giữ nguyên.
- Một mẫu mỗi ca không đo phương sai; không kết luận ý nghĩa thống kê hoặc khả năng chịu tải production. Repository tổng hợp 65 tệp chưa đại diện monorepo lớn, phụ thuộc nhiều ngôn ngữ hay migration thực.
- Chưa kiểm thử mới UI/SSE/đăng nhập token, mất mạng browser, hủy tiến trình, nhiều máy chủ hoặc tải kéo dài. Kiểm thử hạ tầng tiêm lỗi không thay thế các bài thử đó.
- Raw response, phiếu chấm không hợp lệ và các ca thất bại được giữ nguyên. Candidate vẫn chưa có nghiệm thu bởi người độc lập.
