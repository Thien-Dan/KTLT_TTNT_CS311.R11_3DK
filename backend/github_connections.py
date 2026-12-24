"""Process-local GitHub credentials; no secrets are serialized to checkpoints."""

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field


@dataclass(repr=False)
class GitHubWorkspace:
    client: object
    identity: dict
    service: object
    touched: float = field(default_factory=time.monotonic)

    def close(self):
        # Existing worker references lose write credentials as well.
        self.client.token = ""
        self.client.headers = {k: v for k, v in self.client.headers.items() if k != "Authorization"}
        self.service.publisher = None
        self.service.close(wait=False)


class GitHubConnections:
    def __init__(self, factory, *, ttl=3600, capacity=32):
        self.factory = factory
        self.ttl = ttl
        self.capacity = capacity
        self.lock = threading.RLock()
        self.entries = {}

    @staticmethod
    def _key(handle):
        return hashlib.sha256(handle.encode()).hexdigest()

    def _expire(self):
        for key, entry in list(self.entries.items()):
            if time.monotonic() - entry.touched >= self.ttl:
                self.entries.pop(key).close()

    def add(self, client, identity):
        with self.lock:
            self._expire()
            if len(self.entries) >= self.capacity:
                raise ValueError("Có quá nhiều kết nối GitHub đang mở. Thử lại sau.")
            handle = secrets.token_urlsafe(32)
            service = self.factory(client, identity)
            self.entries[self._key(handle)] = GitHubWorkspace(client, identity, service)
            return handle

    def resolve(self, handle):
        with self.lock:
            self._expire()
            entry = self.entries.get(self._key(handle))
            if entry is None:
                raise ValueError("Kết nối GitHub đã hết hạn. Vui lòng kết nối lại.")
            entry.touched = time.monotonic()
            return entry

    def revoke(self, handle):
        with self.lock:
            entry = self.entries.pop(self._key(handle), None)
        if entry:
            entry.close()

    def close(self):
        with self.lock:
            entries, self.entries = list(self.entries.values()), {}
        for entry in entries:
            entry.close()
