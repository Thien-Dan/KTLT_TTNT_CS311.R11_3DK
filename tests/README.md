# Kiểm thử Reviewdesk

Cài `python -m pip install -r requirements-dev.txt`. Chạy từ thư mục gốc của bản sao dự án trên Kaggle. Dùng `python -m pytest tests -q` để chạy toàn bộ hoặc `python -m pytest tests/integrations -q` để kiểm tra riêng phần tích hợp.

| Vị trí | Phạm vi |
| --- | --- |
| `app/` | Phiên, hội thoại, API và giao diện Streamlit |
| `workflow/` | Lập kế hoạch, điều phối reviewer, ngân sách, an toàn, checkpoint và khôi phục |
| `integrations/` | GitHub, duyệt nhận xét, công cụ và MCP |
| `retrieval/` | Tri thức, truy xuất và trích dẫn |
| `evaluation/` | Bộ chấm, chi phí, báo cáo và hồi quy |

Khi chuyển test, kiểm tra [danh sách nghiệm thu](../evals/acceptance.py), [workflow CI](../.github/workflows/) và đường dẫn dữ liệu mẫu. Giữ tên file test duy nhất giữa các thư mục để pytest thu thập đúng module.
