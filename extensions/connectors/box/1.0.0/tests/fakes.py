"""Fake HTTP layer for the Box client tests (no network)."""

from __future__ import annotations


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None, chunks=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self._chunks = chunks
        self.closed = False

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, chunk_size=1):
        yield from self._chunks or []

    def close(self):
        self.closed = True


class FakeSession:
    """Plays queued responses (or exceptions) in order and records every request."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
