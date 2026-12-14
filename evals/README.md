# Bộ đánh giá

## Repo mục tiêu

- Repo: [Amandela1/fastapi-ecommerce-api](https://github.com/Amandela1/fastapi-ecommerce-api), giấy phép MIT.
- Commit gốc: `be4fb1e300d51fcc693e526193cad84c901356a6`, giữ nguyên, không sửa.
- Ở commit này, 110/110 test đạt (Python 3.12, Kaggle, 30/11/2026). Ruff 0.4.8 báo 238 lỗi có sẵn
  (I001, F401, E712). Không sửa hàng loạt: đổi `cột == False` thành `not cột` có thể làm sai truy vấn
  SQLAlchemy, còn xóa import có thể bỏ mất phần đăng ký model.

## Cấu trúc

- `prs/PRxx/change.patch`: thay đổi so với commit gốc. `prs/PRxx/truth.yaml`: đáp án, PR sạch ghi `[]`.
- `prs/make_pr.py`: dựng PR từ commit gốc. Cùng một patch luôn cho ra cùng mã commit.
- `run.py`: review PR rồi chấm. `score.py`: quy tắc chấm. `cost.py`, `pricing.yaml`: token và chi phí.
- `prs/PILOT-xx`: dữ liệu cho `tests/workflow/test_pilot_use_cases.py`, không nằm trong bộ chấm.

- `prs/LARGExx`: PR lớn cho UC-05. `splits.yaml`: các PR thuộc tập giữ lại. Quy ước và checklist nằm trong `../knowledge/`.

Các lệnh đánh giá hiện tại dùng `python -m evals.run`. Các module trước đây trong `eval/` cũng dùng tiền tố `evals.`, ví dụ `python -m evals.phase2_demo --help`. Khi tái lập lệnh trong báo cáo cũ, đổi `python -m eval.` thành `python -m evals.`. Các thư mục `phase2_reports/` và `phase3_results/` lưu kết quả gốc.

## Bộ PR

20 PR: 15 PR có lỗi (10 PR có 2 lỗi, 5 PR có 1 lỗi) và 5 PR sạch. Tổng cộng 25 lỗi, mỗi category 5 lỗi.

| PR | Thay đổi | Lỗi đã cài |
|---|---|---|
| PR01 | Không giảm tồn kho xuống dưới lượng giữ chỗ | logic |
| PR02 | Kiểm tra sản phẩm sắp hết hàng | logic, cần đọc tệp khác |
| PR03 | Tách hàm kiểm tra hạn thẻ quà tặng | sạch |
| PR04 | Tìm đơn hàng theo địa chỉ | security, convention |
| PR05 | Xem tin nhắn của yêu cầu hỗ trợ | security, test |
| PR06 | Ký mã thẻ quà tặng | security, convention |
| PR07 | Giá trung bình theo danh mục | performance, logic |
| PR08 | Đếm đơn hàng từ một thời điểm | convention, performance |
| PR09 | Tìm các SKU chưa tồn tại | performance, test |
| PR10 | Thống kê chi tiêu của khách hàng | security, performance |
| PR11 | Giới hạn thời gian trả hàng | convention |
| PR12 | Tính số trang | logic, test |
| PR13 | Xem trước giá theo công thức | security, performance |
| PR14 | Đổi ngưỡng sắp hết hàng | convention, test |
| PR15 | Tính số ngày giao hàng | logic |
| PR16 | Mở lại yêu cầu hỗ trợ | test |
| PR17 | Thêm số liệu vào lệnh CLI, được phép dùng `print` | sạch |
| PR18 | Đếm thông báo chưa đọc | sạch |
| PR19 | Đổi tên và sửa một tệp | sạch |
| PR20 | Chỉ xóa hằng số không dùng | sạch |

**Tập giữ lại** gồm 7 PR trong `splits.yaml` (5 PR có lỗi, 2 PR sạch), **tập phát triển** gồm 13 PR còn
lại. Khi sửa agent, chỉ chạy `--split dev`. Báo cáo kết quả của cả 20 PR và của từng tập.

**PR lớn** (`--split large`) dùng cho UC-05 và được chấm riêng, không tính vào điểm của 20 PR:

| PR | Thay đổi | Lỗi đã cài |
|---|---|---|
| LARGE01 | 40 tệp, thêm tham số cho `adjust_inventory` | logic, nơi gọi chưa sửa nằm ở tệp khác |
| LARGE02 | Lockfile 5.000 dòng (khoảng 470 KB) và một hàm nhỏ | logic |

**Đã kiểm tra ngày 30/11/2026 (Kaggle, Python 3.12):** cả 20 PR đều áp được lên commit gốc và đạt toàn
bộ test của repo mục tiêu, kể cả test đi kèm PR. Phép thử riêng xác nhận mọi lỗi logic và performance,
4 lỗi security (trừ khóa viết sẵn ở PR06) và lỗi convention ở PR14. Với 5 lỗi test, đã tìm và không thấy
test nào gọi code mới. Khóa ở PR06 và 4 lỗi convention còn lại cần rà bằng cách đọc code. Các kiểm tra
này **không chứng minh PR không có lỗi nào khác**.

Các PR, đáp án và kho tri thức trong `../knowledge/` do Claude soạn, nên khi nộp phải khai báo trong
mục minh bạch sử dụng AI. Ngày 30/11/2026, người dùng xác nhận đã rà xong 22 PR và
không có PR hay đáp án nào thay đổi. Việc xác nhận diễn ra **sau khi xem kết quả chạy thử** PR01, PR03 và PR04. Cùng một trợ lý soạn PR và sửa agent
nên tập giữ lại **không hoàn toàn độc lập**.

## Cách chạy

```powershell
python -m evals.prs.make_pr PR01 --out logs/evals/PR01 --diff logs/evals/PR01.diff
python -m evals.run --all --mode mock --output logs/evals/mock   # không gọi API
python -m evals.run --split dev --mode live --max-cost 2 --output logs/evals/live   # tốn phí API
python -m evals.run --grade logs/evals/live/<run>/results.json   # chấm lại, không gọi API
# Gộp nhiều lần chạy thành một báo cáo mới, không ghi đè báo cáo cũ
python -m evals.report logs/evals/live/*/results.json --title "Baseline" --output docs/<tên mới>.md
```

Lần chạy đầu tiên cần mạng để tải repo mục tiêu. Model giả lập không bao giờ báo lỗi, nên chế độ
`mock` chỉ kiểm tra luồng chạy, **không đo chất lượng**.

Chế độ `live` bắt buộc có `--max-cost` (USD). Trước mỗi PR, nếu chi phí đã dùng cộng với mức cao nhất
của một lượt review (`AGENT_MAX_REVIEW_TOKENS`) vượt giới hạn, lần chạy sẽ dừng và ghi các PR còn lại vào
`not_reviewed`. Khi đó điểm **chỉ tính các PR đã chạy**. Chi phí trong `usage` là ước tính ở mức cao: giá
trong `pricing.yaml` là giá giờ cao điểm, coi như không có cache, và lượt gọi lỗi được tính như đã dùng
hết giới hạn đầu ra. `usage` cũng ghi model thực tế đã chạy và số câu trả lời bị cắt (`truncated_calls`).

`--architecture multi` (mặc định) giống sản phẩm. `--architecture single` giống sản phẩm khi đặt
`ENABLE_MULTI_AGENT=false`. `report.py` chấm lại mọi lần chạy bằng đáp án hiện tại. Nó từ chối gộp các lần
chạy khác code, cấu hình hoặc PR, và không tính trung bình những lần chạy thiếu PR. Báo cáo không ghi chi
tiết từng lỗi của tập giữ lại.

## Giấu đáp án

Agent chỉ nhận diff và đọc được các tệp của repo mục tiêu ở commit của PR. `truth.yaml` chỉ được
mở sau khi mọi lượt review đã kết thúc. Không chép `truth.yaml` vào repo mục tiêu.

## Quy tắc chấm

Một finding khớp với một lỗi khi cùng tệp, cùng category, cùng phía, và có dòng nằm trong
`line_range` hoặc cách `line` tối đa 3 dòng. Ghép một-một, lấy số cặp nhiều nhất. Các quy ước sau
được chốt trước baseline:

- Severity của sản phẩm: `critical` giữ nguyên, `warning` thành `major`, `info` thành `minor`.
  Severity không ảnh hưởng đến việc khớp lỗi.
- Category ngoài danh sách của đề là `other` và không khớp lỗi nào.
- `side` trong đáp án mặc định là `RIGHT`. Với lỗi ở dòng bị xóa, ghi `LEFT` và dùng số dòng của
  phiên bản gốc.
- Review chưa hoàn tất vẫn được tính, lỗi chưa tìm được là bỏ sót. PR sạch chưa hoàn tất không
  được tính vào số finding trung bình.
- Độ chính xác dòng là tỉ lệ finding đúng phía và đúng dòng, trong số các finding đúng tệp và category.

## Thêm một PR

1. Sửa code trên bản clone của commit gốc, dùng LF, rồi lưu `git diff` vào `change.patch`.
2. Nếu PR không cài lỗi `test`, thêm test hợp lý cho code mới. Nếu không, agent báo thiếu test là
   đúng nhưng vẫn bị tính là báo sai. Test không được làm lộ lỗi đã cài.
3. Ghi `truth.yaml` theo số dòng **sau khi** áp patch.
4. Chạy bộ test của repo mục tiêu trên PR, và nhờ một người khác rà lại đáp án.
