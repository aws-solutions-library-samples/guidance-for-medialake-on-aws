"""Node calls to Media Lake carry a caller proof inside their signature.

, section 8. The
authorizer takes a proven node's tenant from its pipeline role's tag.
"""

from __future__ import annotations

import builtins
from typing import Any
from unittest.mock import MagicMock, patch

from medialake_node_core.http_client import HttpClient
from medialake_node_core.models import ModelsClient

API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1"


class Creds:
    access_key = "AKIANODEROLE"
    secret_key = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
    token = "session-token"


def _capture():
    captured: dict[str, Any] = {}

    def fake_request(method, url, **kwargs):
        captured.update(method=method, url=url, **kwargs)
        r = MagicMock()
        r.status_code = 200
        return r

    mod = MagicMock()
    mod.request.side_effect = fake_request
    mod.exceptions.RequestException = Exception
    return mod, captured


def _client():
    return HttpClient(
        correlation_id="c1",
        tenant_id="t1",
        region="us-east-1",
        credentials_provider=lambda: Creds(),
    )


def _lower(headers):
    return {k.lower(): v for k, v in headers.items()}


def test_a_platform_call_carries_a_signed_proof(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", f"{API}/")
    mod, captured = _capture()
    with patch.dict("sys.modules", {"requests": mod}):
        _client().get(f"{API}/assets/a1")
    h = _lower(captured["headers"])
    assert h["x-ml-caller-proof"].startswith("https://sts.us-east-1.amazonaws.com/?")
    assert "AKIANODEROLE" in h["x-ml-caller-proof"]
    assert "x-ml-caller-proof" in h["authorization"].split("SignedHeaders=")[1].split(",")[0]


def test_a_call_to_another_aws_service_carries_no_proof():
    mod, captured = _capture()
    with patch.dict("sys.modules", {"requests": mod}):
        _client().post(
            "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/x/invocations",
            json={},
            sign="bedrock-agentcore",
        )
    assert "x-ml-caller-proof" not in _lower(captured["headers"])


def test_a_node_without_the_shared_utilities_package_still_sends_a_proof(monkeypatch):
    # Container nodes copy medialake_node_core but not shared_utilities, so the
    # proof module ships inside medialake_node_core.
    monkeypatch.setenv("PLATFORM_API_BASE_URL", f"{API}/")
    real_import = builtins.__import__

    def no_shared(name, *a, **kw):
        if name.startswith("shared_utilities"):
            raise ImportError(name)
        return real_import(name, *a, **kw)

    mod, captured = _capture()
    with patch.dict("sys.modules", {"requests": mod}), patch("builtins.__import__", no_shared):
        _client().get(f"{API}/assets/a1")
    assert "AKIANODEROLE" in _lower(captured["headers"])["x-ml-caller-proof"]


def test_a_proof_that_cannot_be_made_leaves_the_call_unproven(monkeypatch):
    from medialake_node_core import caller_proof

    monkeypatch.setenv("PLATFORM_API_BASE_URL", f"{API}/")

    def broken(*_a, **_k):
        raise RuntimeError("no clock")

    monkeypatch.setattr(caller_proof, "proof_headers", broken)
    mod, captured = _capture()
    with patch.dict("sys.modules", {"requests": mod}):
        _client().get(f"{API}/assets/a1")
    h = _lower(captured["headers"])
    assert "x-ml-caller-proof" not in h and "authorization" in h


def test_the_node_copy_of_caller_proof_matches_shared_utilities():
    from pathlib import Path

    layers = Path(__file__).resolve().parents[2]
    node = layers / "node-middleware-python/python/medialake_node_core/caller_proof.py"
    shared = layers / "shared-utilities/python/shared_utilities/caller_proof.py"
    assert node.read_text() == shared.read_text(), "copy shared_utilities/caller_proof.py over it"


def test_a_models_call_carries_a_signed_proof():
    captured: dict[str, Any] = {}

    class Resp:
        status_code = 200
        text = '{"data": {"ok": true}}'

        def json(self):
            return {"data": {"ok": True}}

    def request_fn(method, url, *, data, headers, timeout):
        captured.update(headers=headers)
        return Resp()

    client = ModelsClient(
        base_url="https://abc123.execute-api.us-east-1.amazonaws.com",
        tenant_id="t1",
        correlation_id="c1",
        credentials_provider=lambda: Creds(),
        request_fn=request_fn,
    )
    client._signed_headers("POST", f"{API}/models/invoke", "{}")
    h = _lower(client._signed_headers("POST", f"{API}/models/invoke", "{}"))
    assert h["x-ml-caller-proof"].startswith("https://sts.us-east-1.amazonaws.com/?")
    assert "x-ml-caller-proof" in h["authorization"].split("SignedHeaders=")[1].split(",")[0]
