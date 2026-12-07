"""The tei-cpu-serving 1.1.0 proxy: timing envelope and error pass-through."""

from __future__ import annotations

import importlib.util
import json
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "proxy.py"
spec = importlib.util.spec_from_file_location("tei_proxy", SRC)
proxy = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(proxy)


def test_wraps_the_vectors_with_compute_seconds(monkeypatch):
    seen = {}

    def engine(path, body, timeout):
        seen["path"], seen["body"] = path, body
        return 200, b"[[0.1,0.2],[0.3,0.4]]"

    monkeypatch.setattr(proxy, "call_engine", engine)
    status, raw = proxy.invoke(b'{"inputs":["a","b"],"truncate":true}')
    out = json.loads(raw)
    assert status == 200 and seen["path"] == "/embed"
    assert seen["body"] == b'{"inputs":["a","b"],"truncate":true}'  # forwarded unchanged
    assert out["embeddings"] == [[0.1, 0.2], [0.3, 0.4]]
    assert out["medialake"]["computeSeconds"] >= 0


def test_passes_tei_errors_through(monkeypatch):
    monkeypatch.setattr(proxy, "call_engine", lambda *a: (422, b'{"error":"missing inputs"}'))
    assert proxy.invoke(b"{}") == (422, b'{"error":"missing inputs"}')


def test_a_non_json_answer_is_a_502(monkeypatch):
    monkeypatch.setattr(proxy, "call_engine", lambda *a: (200, b"oops"))
    status, _ = proxy.invoke(b"{}")
    assert status == 502
