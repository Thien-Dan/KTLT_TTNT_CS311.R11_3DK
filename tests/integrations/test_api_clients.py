"""REST and streaming protocol boundaries used by the thin UI."""

import json

import httpx
import pytest

from app.api_client import APIError, ReviewAPI
from app.event_stream import SSEDecoder, TimelineStreams


def test_rest_client_paths_errors_and_encoded_thread():
    requests = []
    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/missing"):
            return httpx.Response(404, json={"detail": "Không tìm thấy phiên"})
        return httpx.Response(200, json={"ok": True})
    client = ReviewAPI("http://backend", client=httpx.Client(base_url="http://backend", transport=httpx.MockTransport(handler)))
    assert client.session("thread") == {"ok": True}
    assert client.preview({"kind": "pr"}) == {"ok": True}
    assert json.loads(requests[-1].content) == {"kind": "pr"}
    with pytest.raises(APIError, match="404"):
        client.session("missing")
    for url in ("file:///tmp/db", "http://user:secret@backend", "http://backend?token=x"):
        with pytest.raises(ValueError):
            ReviewAPI(url)


def test_sse_multiline_data_and_id():
    decoder = SSEDecoder()
    for line in (": keepalive", "event: step", "id: cursor", 'data: {"thought":', 'data: "Done"}'):
        assert decoder.feed(line) is None
    event = decoder.feed("")
    assert event["id"] == "cursor" and event["event"] == "step"
    assert json.loads(event["data"]) == {"thought": "Done"}


def test_sse_reader_reconnects_with_cursor_and_stops_at_hitl(monkeypatch):
    captured = []
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def raise_for_status(self):
            pass
        def iter_lines(self):
            if len(captured) == 1:
                yield from ["event: step", "id: first", 'data: {"agent_role":"security","step_number":1}', ""]
            else:
                yield from ["event: status", "id: final", 'data: {"status":"awaiting_review"}', ""]
    class Client:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def stream(self, method, url, headers):
            captured.append(headers)
            return Response()
    monkeypatch.setattr("app.event_stream.httpx.Client", Client)
    monitor = TimelineStreams("http://backend", headers={"X-Review-Session": "opaque-handle"})
    monitor.watch("thread")
    entry = monitor.entries["thread"]
    entry.worker.join(timeout=5)
    assert not entry.worker.is_alive() and entry.done
    assert captured == [{"X-Review-Session": "opaque-handle"}, {"X-Review-Session": "opaque-handle", "Last-Event-ID": "first"}]
    assert len(monitor.snapshot("thread")[0]) == 2
    monitor.watch("thread")
    assert len(captured) == 2  # no reconnect loop while the human is editing
