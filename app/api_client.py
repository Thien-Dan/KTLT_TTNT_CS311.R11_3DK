"""UI boundary: JSON over HTTP, no agent/service/database imports."""

import os
from urllib.parse import quote, urlparse

import httpx


class APIError(Exception):
    pass


class ReviewAPI:
    def __init__(self, base_url=None, *, client=None):
        self.base_url = (base_url or os.getenv("BACKEND_URL", "http://127.0.0.1:8000")).rstrip("/")
        url = urlparse(self.base_url)
        if url.scheme not in {"http", "https"} or not url.netloc or url.username or url.password or url.query or url.fragment:
            raise ValueError("Backend URL phải là HTTP(S) URL, không chứa credentials/query.")
        self._owns_client = client is None
        self.client = client or httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(65.0, connect=5.0))
        self.workspace_key = None

    def close(self) -> None:
        if self._owns_client:
            self.client.close()
            self._owns_client = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def headers(self):
        return {"X-Review-Session": self.workspace_key} if self.workspace_key else {}

    def request(self, method, path, **kwargs):
        try:
            response = self.client.request(method, path, headers=self.headers(), **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            try:
                detail = exc.response.json().get("detail", "Yêu cầu không thành công")
                if not isinstance(detail, str):
                    detail = "Đầu vào chưa hợp lệ. Kiểm tra các trường đã chọn."
            except ValueError:
                detail = "Backend trả về lỗi. Thử lại sau."
            raise APIError(f"{exc.response.status_code} · {detail}") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise APIError("Không kết nối được backend. Kiểm tra URL và khởi động FastAPI.") from exc

    def health(self):
        return self.request("GET", "/healthz")

    def connection(self):
        return self.request("GET", "/api/v1/github/connection")

    def connect(self, token):
        parsed = urlparse(self.base_url)
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise APIError("Kết nối token cần HTTPS hoặc backend localhost.")
        try:
            result = self.request("POST", "/api/v1/github/connection", json={"token": token})
            handle = result["connection_id"]
            login = result["login"]
        except (APIError, KeyError):
            raise APIError("Không kết nối được GitHub. Kiểm tra token, quyền truy cập và backend.") from None
        old_handle = self.workspace_key
        if old_handle:
            try:
                self.request("DELETE", "/api/v1/github/connection")
            except APIError:
                pass
        self.workspace_key = handle
        return login

    def disconnect(self):
        try:
            if self.workspace_key:
                self.request("DELETE", "/api/v1/github/connection")
        finally:
            self.workspace_key = None

    def repositories(self, page=1):
        return self.request("GET", "/api/v1/github/repositories", params={"page": page})

    def choices(self, repository, kind, page=1, state="open"):
        owner, repo = repository.split("/", 1)
        return self.request("GET", f"/api/v1/github/repositories/{quote(owner, safe='')}/{quote(repo, safe='')}/{kind}",
                            params={"page": page, "state": state})

    def preview(self, selection):
        return self.request("POST", "/api/v1/github/preview", json=selection)

    def sessions(self):
        return self.request("GET", "/api/v1/reviews", params={"limit": 30})

    def session(self, thread_id):
        return self.request("GET", f"/api/v1/reviews/{quote(thread_id, safe='')}")

    def start(self, payload):
        return self.request("POST", "/api/v1/reviews", json=payload)

    def action(self, thread_id, action, payload=None):
        return self.request("POST", f"/api/v1/reviews/{quote(thread_id, safe='')}/{action}",
                            **({"json": payload} if payload is not None else {}))
