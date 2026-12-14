# Reviewdesk · Code Review Agent

**SE373 · Nhóm 52 · Đề tài 02** · [Báo cáo kỹ thuật](docs/BAO_CAO.md) · [Kiến trúc](docs/ARCHITECTURE.md) · [Hồ sơ nộp](docs/README.md) · [Trace mẫu](docs/sample_traces/)

Reviewdesk nhận bản vá hoặc pull request GitHub, tìm lỗi và đưa ra nhận xét theo từng dòng. Người duyệt có thể hỏi lại về bằng chứng, chỉnh sửa hoặc loại bỏ từng nhận xét. Mặc định, kết quả được lưu nội bộ. Để đăng lên GitHub, người duyệt phải chọn công bố và xác nhận trên đúng phiên bản PR đã phân tích.

## 1. Phạm vi triển khai

| Use case | Kết quả có thể xem | Kiến thức |
|---|---|---|
| UC-01 · Review diff | Dòng OLD/NEW, mức độ, độ tin cậy và đề xuất sửa | K1, K2 |
| UC-02 · Quy ước nhóm | Quy tắc được truy xuất và nguồn trích dẫn | K3 |
| UC-04 · Đa tác tử | Bốn chuyên gia, xác minh chéo và hợp nhất phát hiện | K6, K7 |
| UC-05 · PR lớn | Độ phủ từng tệp, tạm dừng và tiếp tục từ checkpoint | K4, K5 |
| UC-07 · Phê duyệt | Bản nháp, quyết định và nhật ký công bố | K5, K8 |
| UC-09 · MCP | Công cụ PR, tài nguyên và quyền theo repository | K6, K8 |

## 2. Chạy trên máy cá nhân

Cần Python 3.11 trở lên, Node.js 22.12 trở lên, npm và Git. Các lệnh PowerShell dưới đây bắt đầu tại thư mục gốc của repo.

### Backend · cửa sổ 1

```powershell
# Lần đầu
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Để dùng model thật, điền `DEEPSEEK_API_KEY` trong `.env` trước khi bật backend. Mặc định dùng `deepseek-v4-flash`. Review và hội thoại với model thật phát sinh phí API. Mỗi lần mở lại PowerShell, kích hoạt venv rồi chạy:

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Kiểm tra [trạng thái backend](http://127.0.0.1:8000/healthz). Giữ cửa sổ này mở.

### Giao diện · cửa sổ 2

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

Mở [Reviewdesk](http://127.0.0.1:5173) hoặc địa chỉ Vite in trên terminal. Chỉ cần chạy lại `npm.cmd ci` khi cài mới hoặc đổi lockfile. Nếu dùng backend ở cổng khác, đặt `$env:API_PROXY_TARGET` bằng URL backend trước khi khởi động Vite. Dừng từng tiến trình bằng Ctrl+C.

### Thử một bản vá

1. Mở lượt kiểm tra mới và đính kèm [bản vá PR01](evals/prs/PR01/change.patch). Chỉ gửi tệp `change.patch`.
2. Gửi yêu cầu “Review thay đổi này”. Việc đính kèm tệp riêng lẻ chưa khởi chạy phân tích.
3. Xem vị trí, bằng chứng và độ phủ. Khi thiếu ngữ cảnh, bản vá rời có thể cho kết quả khác với PR có nguồn ghim.
4. Duyệt các nhận xét và lưu nội bộ. Với phiên bị gián đoạn, xem [các cách tiếp tục](docs/ARCHITECTURE.md#6-lưu-trạng-thái-kiểm-soát-chi-phí-và-phục-hồi).

Để xem luồng mẫu mà không gọi model, mở [trace của sáu UC](docs/sample_traces/README.md).

## 3. Repository mục tiêu và quyền GitHub

- **Nguồn chuẩn** · [Amandela1/fastapi-ecommerce-api](https://github.com/Amandela1/fastapi-ecommerce-api/tree/be4fb1e300d51fcc693e526193cad84c901356a6), giấy phép MIT, commit `be4fb1e300d51fcc693e526193cad84c901356a6`.
- **Repo demo riêng của nhóm** · [Thien-Dan/fastapi-ecommerce-api-demo](https://github.com/Thien-Dan/fastapi-ecommerce-api-demo). PR #1 tương ứng PR04, #2 tương ứng PR03, #3 tương ứng LARGE02. Chỉ công bố trong repo nhóm có quyền thử nghiệm.
- **Kết nối** · Chọn **Kết nối GitHub** trong Reviewdesk, nhập fine-grained PAT giới hạn cho repo demo và chọn PR. Backend giữ token trong bộ nhớ. Không đưa token vào tin nhắn, bản vá, trace hay Git.

| Quyền PAT đã ghi nhận cho demo | Mức | Tác vụ |
|---|---|---|
| Metadata | Read | Nhận diện repo |
| Contents | Read | Đọc nguồn theo commit |
| Pull requests | Write | Đọc PR và đăng review sau duyệt |
| Commit statuses | Write | Gửi trạng thái khi người duyệt yêu cầu |

Nếu chỉ xem PR, dùng Pull requests ở mức Read và bỏ quyền ghi trạng thái. Quyền PAT, quyền tài khoản và phạm vi MCP được kiểm tra riêng. Khi head SHA thay đổi, hãy tạo lượt review mới.

## 4. Cấu hình

| Biến trong [.env.example](.env.example) | Giá trị ban đầu | Tác dụng |
|---|---|---|
| `ENABLE_MULTI_AGENT` | `true` | Chạy bốn chuyên gia. Đặt `false` để dùng Single |
| `AGENT_IMPACT_PLANNER` | `false` | Lập câu hỏi xuyên tệp trước vòng phân tích Multi |
| `RAG_ENABLE_SEMANTIC` | `false` | Dùng BM25. Để bổ sung vector, cài `requirements-rag.txt` và chuẩn bị model MiniLM trong cache |
| `PR_TOOLS_ENABLED` | `false` | Bật MCP khi đã đặt `PR_TOOLS_REPOSITORIES`, ví dụ `Thien-Dan/fastapi-ecommerce-api-demo` |
| `AGENT_APPROVAL_TIMEOUT_SECONDS` | `86400` | Thời hạn chờ duyệt |

Khởi động lại backend sau khi đổi cấu hình. Xem [hướng dẫn MCP](docs/UC09_PR_TOOLS.md) để cấu hình quyền, nhật ký và client stdio. Dữ liệu phiên nằm trong `logs/`. Không đưa cơ sở dữ liệu phiên thật vào gói nộp.

## 5. Đánh giá và tái lập

[Bộ đánh giá](evals/README.md) gồm 20 PR thường và 2 PR lớn. Các lệnh sau dùng trên môi trường đánh giá Kaggle đã cài thư viện, tại thư mục gốc của bản sao repo. Dùng thư mục đầu ra mới mỗi lần chạy.

```bash
python -m pip install -r requirements-dev.txt
python -m rag validate
python -m evals.rag_eval --mode bm25 --output logs/evals/rag-01
python -m evals.acceptance --output logs/evals/acceptance-01
python -m evals.run --all --mode mock --output logs/evals/mock-01
```

Chế độ mock kiểm tra luồng xử lý bằng phản hồi giả lập. Xem [kết quả và phương pháp đo](docs/BAO_CAO_KY_THUAT_CHI_TIET.md) để phân biệt nghiệm thu offline và đánh giá model thật. Các lệnh dựng PR và chấm lại nằm trong [hướng dẫn eval](evals/README.md#cách-chạy).

Để thử công cụ đọc diff và tìm mã nguồn, chạy `python -m examples.demo_review_tools` từ thư mục gốc. Các ví dụ [Streamlit](examples/phase2/README.md) và [kiểm thử](tests/README.md) dùng `requirements-dev.txt`.

## 6. Bản đồ mã nguồn

| Thư mục | Điểm vào |
|---|---|
| [frontend](frontend/) → [backend](backend/) | React/Vite → FastAPI, REST và SSE |
| [app](app/) → [agent](agent/) | [Quản lý phiên](app/session_service.py) → [đồ thị review](agent/workflow.py) |
| [skills](skills/) và [rag](rag/) | Chỉ dẫn review và truy xuất từ [quy ước nhóm](knowledge/) cùng [catalog](knowledge_base/) |
| [github_integration](github_integration/) và [pr_tools](pr_tools/) | GitHub REST, publisher và MCP server |
| [evals](evals/) và [tests](tests/) | Dữ liệu, bộ chấm, kiểm thử và nghiệm thu |
| [docs](docs/) | Báo cáo, sơ đồ, kịch bản demo và bằng chứng theo [mục 7 của đề tài](docs/2026-10-06_de_tai_02_code_review_agent.md#7-sản-phẩm-nộp) |
