"""The vllm-serving proxy: request bounds, the bundle check and the response envelope."""

from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "serve.py"
spec = importlib.util.spec_from_file_location("vllm_serve", SRC)
serve = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(serve)


def body(**doc):
    return json.dumps(doc).encode()


def test_parse_keeps_reviewed_fields_and_bounds_tokens():
    out = serve.parse_request(
        body(
            messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}],
            max_tokens=10**6,
            temperature=0.2,
            stop="END",
        )
    )
    assert out["model"] == "model"
    assert out["stream"] is False
    assert out["max_tokens"] == serve.MAX_OUTPUT_TOKENS
    assert out["temperature"] == 0.2
    assert out["stop"] == ["END"]


@pytest.mark.parametrize(
    "doc",
    [
        {"messages": []},
        {"messages": [{"role": "tool", "content": "x"}]},
        {"messages": [{"role": "user", "content": [{"type": "text"}]}]},
        {"messages": [{"role": "user", "content": "x", "name": "n"}]},
        {"messages": [{"role": "user", "content": "x"}], "tools": []},
        {"messages": [{"role": "user", "content": "x"}], "temperature": 3},
        {"messages": [{"role": "user", "content": "x"}], "max_tokens": True},
        {"messages": [{"role": "user", "content": "x"}], "stop": ["a"] * 5},
    ],
)
def test_parse_refuses(doc):
    with pytest.raises(serve.RequestError):
        serve.parse_request(json.dumps(doc).encode())


def test_parse_refuses_non_json():
    with pytest.raises(serve.RequestError):
        serve.parse_request(b"{")


def test_invocation_adds_compute_seconds(monkeypatch):
    seen = {}

    def engine(path, data=None, timeout=5):
        seen["path"], seen["body"] = path, json.loads(data)
        return 200, json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()

    monkeypatch.setattr(serve, "_engine", engine)
    monkeypatch.setenv("MEDIALAKE_BUNDLE_DIGEST", "a" * 64)
    status, out = serve.handle_invocation(body(messages=[{"role": "user", "content": "hi"}]))
    assert status == 200
    assert seen["path"] == "/v1/chat/completions"
    assert seen["body"]["max_tokens"] == 1024
    assert out["medialake"]["bundleDigest"] == "a" * 64
    assert out["medialake"]["computeSeconds"] >= 0


def test_invocation_maps_engine_errors(monkeypatch):
    monkeypatch.setattr(
        serve, "_engine", lambda *a, **k: (400, b'{"error":{"message":"too long"}}')
    )
    status, out = serve.handle_invocation(body(messages=[{"role": "user", "content": "hi"}]))
    assert status == 400 and out["error"]["code"] == "ENGINE_REFUSED"
    monkeypatch.setattr(serve, "_engine", lambda *a, **k: (500, b"boom"))
    status, out = serve.handle_invocation(body(messages=[{"role": "user", "content": "hi"}]))
    assert status == 502 and out["error"]["code"] == "ENGINE_FAILED"


def test_invalid_request_never_reaches_engine(monkeypatch):
    monkeypatch.setattr(serve, "_engine", lambda *a, **k: pytest.fail("engine called"))
    status, out = serve.handle_invocation(b"[]")
    assert status == 400 and out["error"]["code"] == "REQUEST_INVALID"


def test_model_dir_check(tmp_path):
    (tmp_path / "_bundle.json").write_text("{}")
    (tmp_path / "config.json").write_text("{}")
    serve.check_model_dir(tmp_path, ["config.json"])
    (tmp_path / "extra.txt").write_text("x")
    with pytest.raises(RuntimeError, match="not in the bundle"):
        serve.check_model_dir(tmp_path, ["config.json"])
    (tmp_path / "extra.txt").unlink()
    (tmp_path / "modeling.py").write_text("x")
    with pytest.raises(RuntimeError, match="Python file"):
        serve.check_model_dir(tmp_path, ["config.json", "modeling.py"])


def test_engine_command_has_no_remote_code():
    cmd = serve.engine_command()
    assert "--trust-remote-code" not in cmd
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
