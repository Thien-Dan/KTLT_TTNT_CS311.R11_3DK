# Quy ước code

Quy ước cho repo mục tiêu `Amandela1/fastapi-ecommerce-api` ở commit `be4fb1e`. Nhóm 52 viết dựa trên
code hiện có. Đây không phải quy định của tác giả repo gốc.

- Chỉ xét những dòng PR thay đổi, không yêu cầu tác giả PR sửa code cũ.
- Chỉ báo vi phạm khi tệp đúng `languages`, khớp `paths` và không thuộc trường hợp ngoại lệ.
- Mỗi mục `##` là một quy tắc. Khối `yaml` đầu tiên của mục là metadata.

## CONV-001: Không dùng `print` để ghi log

```yaml
group: logging
languages: [python]
paths: ["app/**"]
```

Ghi log bằng logger của module, không dùng `print`.

**Ngoại lệ:** `app/cli/**` được dùng `print` để trả kết quả cho người chạy lệnh. `scripts/**` nằm ngoài phạm vi quy tắc.

Đúng:

```python
logger.info("Order %s created", order.id)
```

Sai:

```python
print("Order created", order.id)
```

## CONV-002: Tên logger bắt đầu bằng `ecommerce.`

```yaml
group: logging
languages: [python]
paths: ["app/**"]
```

Tạo logger bằng `logging.getLogger("ecommerce.<tên>")` để cấu hình log theo cùng một nhánh.

**Ngoại lệ:** Không có.

Đúng:

```python
logger = logging.getLogger("ecommerce.returns")
```

Sai:

```python
logger = logging.getLogger(__name__)
```

## CONV-003: Truyền tham số cho logger, không ghép chuỗi trước

```yaml
group: logging
languages: [python]
paths: ["app/**"]
```

Dùng `%s` và truyền giá trị làm tham số. Không dùng f-string, `+` hay `.format()` trong lời gọi logger.

**Ngoại lệ:** Không có.

Đúng:

```python
logger.warning("Low stock for %s", product_id)
```

Sai:

```python
logger.warning(f"Low stock for {product_id}")
```

## CONV-004: Đọc cấu hình qua `get_settings()`

```yaml
group: config
languages: [python]
paths: ["app/**"]
```

Khai báo cấu hình trong `Settings` (`app/config.py`) và đọc qua `get_settings()`. Không gọi `os.getenv` hay `os.environ`.

**Ngoại lệ:** `app/integrations/storage.py` đọc `S3_BUCKET` trực tiếp.

Đúng:

```python
hours = get_settings().cart_expiry_hours
```

Sai:

```python
hours = int(os.getenv("CART_HOURS", "24"))
```

## CONV-005: Router không truy vấn database trực tiếp

```yaml
group: layering
languages: [python]
paths: ["app/routers/**"]
```

Router chỉ nhận request và gọi service. Đặt `db.query`, `db.add` và `db.commit` trong `app/services/`.

**Ngoại lệ:** Các dòng đã có từ trước trong `addresses.py`, `admin.py`, `auth.py`, `reviews.py`, `warehouses.py`, `wishlist.py`. Endpoint mới trong các tệp này vẫn phải theo quy tắc.

Đúng:

```python
return order_service.get_user_orders(db, user.id)
```

Sai:

```python
return db.query(Order).filter(Order.user_id == user.id).all()
```

## CONV-006: Repository không commit

```yaml
group: layering
languages: [python]
paths: ["app/repositories/**"]
```

Repository chỉ truy vấn, `add`, `delete` hoặc `flush`. Service quyết định thời điểm commit.

**Ngoại lệ:** Không có.

Đúng:

```python
self.db.flush()
```

Sai:

```python
self.db.commit()
```

## CONV-007: Repository và model không ném `HTTPException`

```yaml
group: layering
languages: [python]
paths: ["app/repositories/**", "app/models/**"]
```

Trả về `None` hoặc ném lỗi Python thông thường. Service hoặc router đổi thành lỗi HTTP.

**Ngoại lệ:** Không có.

Đúng:

```python
return query.first()
```

Sai:

```python
raise HTTPException(status_code=404, detail="Not found")
```

## CONV-008: Endpoint trả đối tượng ORM phải có `response_model`

```yaml
group: api
languages: [python]
paths: ["app/routers/**"]
```

Khai báo `response_model` là schema trong `app/schemas/` khi endpoint trả về đối tượng ORM hoặc danh sách đối tượng ORM.

**Ngoại lệ:** Endpoint trả 204, tệp, văn bản hoặc `dict` tự tạo. Các endpoint đã có từ trước, như `POST /orders/{order_id}/payments`.

Đúng:

```python
@router.get("/{id}", response_model=OrderResponse)
```

Sai:

```python
@router.get("/{id}")  # trả về Order
```

## CONV-009: Mã trạng thái khi tạo và xóa

```yaml
group: api
languages: [python]
paths: ["app/routers/**"]
```

Endpoint `POST` tạo tài nguyên trả 201. Endpoint `DELETE` không có nội dung trả về thì trả 204.

**Ngoại lệ:** `POST` để thực hiện hành động hoặc tính toán, không tạo tài nguyên, như `/auth/login` và `/discounts/validate`.

Đúng:

```python
@router.post("", response_model=TagResponse, status_code=201)
```

Sai:

```python
@router.post("", response_model=TagResponse)
```

## CONV-010: Schema đặt tên theo mục đích

```yaml
group: naming
languages: [python]
paths: ["app/schemas/**"]
```

Schema tạo, cập nhật và trả về của một thực thể lần lượt có hậu tố `Create`, `Update` và `Response`.

**Ngoại lệ:** Schema cho một hành động riêng, như `RefundRequest`, `InventoryAdjust`.

Đúng:

```python
class SupplierCreate(BaseModel):
```

Sai:

```python
class NewSupplierInput(BaseModel):
```

## CONV-011: Schema đọc từ ORM phải bật `from_attributes`

```yaml
group: api
languages: [python]
paths: ["app/schemas/**"]
```

Schema `...Response` đọc từ đối tượng ORM phải bật `from_attributes`, trong `class Config` hoặc `model_config`.

**Ngoại lệ:** Schema chỉ nhận `dict`.

Đúng:

```python
class Config:
    from_attributes = True
```

Sai:

```python
class Config:
    orm_mode = True
```

## CONV-012: Thời điểm hiện tại dùng UTC có múi giờ

```yaml
group: datetime
languages: [python]
paths: ["app/services/**", "app/domain/**"]
```

Dùng `datetime.now(timezone.utc)`. Xem ADR-003.

**Ngoại lệ:** Khi ghi hoặc so sánh với cột không có múi giờ thì được dùng `datetime.utcnow()`, như `Cart.expires_at`. `default` của cột trong `app/models/**` nằm ngoài phạm vi.

Đúng:

```python
order.shipped_at = datetime.now(timezone.utc)
```

Sai:

```python
order.shipped_at = datetime.now()
```

## CONV-013: Giới hạn nghiệp vụ là hằng số có tên

```yaml
group: constants
languages: [python]
paths: ["app/services/**", "app/domain/**"]
```

Đặt giới hạn và ngưỡng nghiệp vụ trong `app/core/constants.py`, hoặc trong `Settings` nếu cần thay đổi theo môi trường. Không viết số trực tiếp trong điều kiện.

**Ngoại lệ:** 0, 1, số chữ số khi làm tròn và mã HTTP.

Đúng:

```python
if days > MAX_RETURN_DAYS:
```

Sai:

```python
if days > 30:
```

## CONV-014: So sánh trạng thái bằng enum

```yaml
group: constants
languages: [python]
paths: ["app/services/**", "app/routers/**", "app/domain/**", "app/repositories/**"]
```

Khi model dùng enum cho trạng thái, so sánh và gán bằng enum, không dùng chuỗi.

**Ngoại lệ:** `Payment.status` là cột chuỗi, không có enum.

Đúng:

```python
order.status == OrderStatus.SHIPPED
```

Sai:

```python
order.status == "shipped"
```

## CONV-015: Làm tròn tiền đến 2 chữ số trước khi lưu

```yaml
group: money
languages: [python]
paths: ["app/services/**", "app/domain/**"]
```

Làm tròn số tiền vừa tính bằng `round(value, 2)` trước khi gán vào model.

**Ngoại lệ:** Số tiền lấy nguyên từ request hoặc từ một cột khác.

Đúng:

```python
order.total_amount = round(subtotal + tax, 2)
```

Sai:

```python
order.total_amount = subtotal + tax
```

## CONV-016: Service nhận `db` làm tham số đầu tiên

```yaml
group: service
languages: [python]
paths: ["app/services/**"]
```

Hàm công khai cần truy cập database nhận `db: Session` làm tham số đầu tiên, không tự tạo `SessionLocal()`.

**Ngoại lệ:** Hàm không truy cập database, như `hash_password`. Hàm riêng bắt đầu bằng `_`.

Đúng:

```python
def get_supplier(db: Session, supplier_id: int) -> Supplier:
```

Sai:

```python
def get_supplier(supplier_id: int) -> Supplier:
```

## CONV-017: Hàm service công khai có kiểu trả về

```yaml
group: service
languages: [python]
paths: ["app/services/**"]
```

Hàm công khai mới phải khai báo kiểu trả về, kể cả `-> None`.

**Ngoại lệ:** Hàm đã có từ trước. Hàm riêng bắt đầu bằng `_`.

Đúng:

```python
def list_tags(db: Session) -> List[Tag]:
```

Sai:

```python
def list_tags(db: Session):
```

## CONV-018: Đặt tên theo kiểu chữ của Python

```yaml
group: naming
languages: [python]
paths: ["app/**", "tests/**"]
```

Hàm và biến dùng `snake_case`, lớp dùng `PascalCase`, hằng số dùng `UPPER_CASE`.

**Ngoại lệ:** Tên do thư viện yêu cầu.

Đúng:

```python
def get_open_orders(db: Session) -> List[Order]:
```

Sai:

```python
def getOpenOrders(db: Session) -> List[Order]:
```

## CONV-019: Ghi nhật ký admin qua `log_admin_action`

```yaml
group: audit
languages: [python]
paths: ["app/services/**", "app/routers/**"]
```

Khi ghi nhật ký thao tác của admin, gọi `log_admin_action` (`app/utils/audit_helper.py`), không gọi thẳng `audit.record`.

**Ngoại lệ:** `app/services/audit.py`, nơi định nghĩa `record`.

Đúng:

```python
log_admin_action(db, "order.refund", "order", str(order.id))
```

Sai:

```python
audit.record(db, "order.refund", "order", str(order.id))
```

## CONV-020: Sự kiện webhook dùng enum `WebhookEvent`

```yaml
group: constants
languages: [python]
paths: ["app/services/**", "app/domain/**"]
```

Truyền thành viên của `WebhookEvent` cho `dispatch_event`, không truyền chuỗi.

**Ngoại lệ:** Không có.

Đúng:

```python
dispatch_event(db, WebhookEvent.ORDER_CREATED, payload)
```

Sai:

```python
dispatch_event(db, "order.created", payload)
```

## CONV-021: Giữ nguyên nhân khi đổi exception

```yaml
group: errors
languages: [python]
paths: ["app/**"]
```

Khi bắt một exception rồi ném exception khác, dùng `raise ... from exc`.

**Ngoại lệ:** `raise` không tham số để ném lại đúng exception đã bắt.

Đúng:

```python
raise HTTPException(status_code=401, detail="Invalid") from exc
```

Sai:

```python
raise HTTPException(status_code=401, detail="Invalid")
```

## CONV-022: Lời gọi HTTP ra ngoài phải có timeout

```yaml
group: http
languages: [python]
paths: ["app/**"]
```

Mọi `httpx.Client` hoặc lời gọi `httpx` trực tiếp phải khai báo `timeout` là một số giây cụ thể.

**Ngoại lệ:** Không có.

Đúng:

```python
httpx.Client(timeout=5.0)
```

Sai:

```python
httpx.Client(timeout=None)
```

## CONV-023: Test dùng fixture chung

```yaml
group: testing
languages: [python]
paths: ["tests/**"]
```

Test cần API hoặc database dùng fixture `client` và `db` trong `tests/conftest.py`, không tự tạo engine hay `TestClient`.

**Ngoại lệ:** Unit test không cần API hay database.

Đúng:

```python
def test_list_tags(client, db):
```

Sai:

```python
client = TestClient(app)
```

## CONV-024: Không dùng kiểu `any` trong TypeScript

```yaml
group: typing
languages: [typescript]
paths: ["**/*.ts", "**/*.tsx"]
```

Khai báo kiểu cụ thể. Khi chưa biết kiểu, dùng `unknown` rồi kiểm tra trước khi dùng.

**Ngoại lệ:** Không có. Repo mục tiêu hiện chưa có tệp TypeScript. Quy tắc này dùng để kiểm tra bộ lọc ngôn ngữ và không được áp dụng cho tệp Python.

Đúng:

```typescript
const body: unknown = await response.json()
```

Sai:

```typescript
const body: any = await response.json()
```
