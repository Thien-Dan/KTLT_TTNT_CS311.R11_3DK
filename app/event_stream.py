"""Bounded SSE subscribers running on daemon background threads."""

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

TERMINAL = {"completed", "failed", "incomplete", "paused", "awaiting_review"}


class SSEDecoder:
    def __init__(self):
        self.event = "message"
        self.id = None
        self.data = []

    def feed(self, line):
        if not line:
            result = {"event": self.event, "id": self.id, "data": "\n".join(self.data)} if self.data else None
            self.event, self.id, self.data = "message", None, []
            return result
        if line.startswith(":"):
            return None
        key, sep, value = line.partition(":")
        if sep:
            value = value.removeprefix(" ")
            if key == "data":
                self.data.append(value)
            elif key == "event":
                self.event = value
            elif key == "id" and "\x00" not in value:
                self.id = value
        return None


@dataclass
class Subscription:
    events: deque = field(default_factory=lambda: deque(maxlen=400))
    stop: threading.Event = field(default_factory=threading.Event)
    cursor: str | None = None
    done: bool = False
    error: str | None = None
    worker: threading.Thread | None = None
    touched: float = field(default_factory=time.monotonic)


class TimelineStreams:
    def __init__(self, base_url, headers=None):
        self.base_url = base_url
        self.headers = dict(headers or {})
        self.lock = threading.RLock()
        self.entries = {}

    def watch(self, thread_id, *, restart=False):
        with self.lock:
            for key, old in list(self.entries.items()):
                if time.monotonic() - old.touched > 900:
                    old.stop.set()
                    self.entries.pop(key)
            if thread_id not in self.entries and len(self.entries) >= 20:
                oldest = min(self.entries, key=lambda key: self.entries[key].touched)
                self.entries.pop(oldest).stop.set()
            entry = self.entries.setdefault(thread_id, Subscription())
            entry.touched = time.monotonic()
            if restart:
                entry.stop.set()
                entry = Subscription(events=deque(entry.events, maxlen=400), cursor=entry.cursor)
                self.entries[thread_id] = entry
            if entry.worker and entry.worker.is_alive():
                return
            if entry.done and not restart:
                return
            entry.done = False
            entry.stop.clear()
            entry.worker = threading.Thread(target=self._run, args=(thread_id, entry), daemon=True)
            entry.worker.start()

    def snapshot(self, thread_id):
        with self.lock:
            entry = self.entries.get(thread_id)
            return (list(entry.events), entry.error) if entry else ([], None)

    def stop_all(self):
        with self.lock:
            for entry in self.entries.values():
                entry.stop.set()

    def _run(self, thread_id, entry):
        decoder = SSEDecoder()
        while not entry.stop.is_set() and time.monotonic() - entry.touched < 900:
            try:
                headers = {**self.headers, **({"Last-Event-ID": entry.cursor} if entry.cursor else {})}
                url = f"{self.base_url}/api/v1/reviews/{quote(thread_id, safe='')}/trace"
                with httpx.Client(timeout=httpx.Timeout(30.0, connect=5.0)) as client, client.stream("GET", url, headers=headers) as response:
                    response.raise_for_status()
                    with self.lock:
                        entry.error = None
                    for line in response.iter_lines():
                        if entry.stop.is_set():
                            return
                        event = decoder.feed(line)
                        if not event:
                            continue
                        data = json.loads(event["data"]) if event["data"] else {}
                        if not isinstance(data, dict):
                            continue
                        with self.lock:
                            # Advance only after parsing a complete event.
                            entry.cursor = event["id"] or entry.cursor
                            if event["event"] != "heartbeat":
                                entry.events.append({**data, "event": event["event"]})
                        if event["event"] == "status" and data.get("status") in TERMINAL:
                            with self.lock:
                                entry.done = True
                            return
                decoder = SSEDecoder()
            except (httpx.HTTPError, ValueError):
                with self.lock:
                    entry.error = "Đang kết nối lại timeline… Tiến độ phiên vẫn được lưu trên backend."
                decoder = SSEDecoder()
            entry.stop.wait(2)
