"""The container around the run: the AgentCore entrypoint, its I/O and its packaging."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STRANDS = ROOT.parents[1] / "interface-agent" / "1.0.0"
_MARK = "# ---------------------------------------------------------------- "


def _section(text: str) -> str:
    start = text.index(_MARK + "transport")
    end = text.index(_MARK + "prompt") if _MARK + "prompt" in text else len(text)
    return text[start:end].rstrip()


def test_transport_and_machine_token_are_the_interface_agents():
    mine = _section((ROOT / "src" / "runtime_io.py").read_text())
    theirs = _section((STRANDS / "src" / "fabric_run.py").read_text())
    assert mine == theirs


@pytest.fixture
def server(monkeypatch):
    """Import server.py with a stub AgentCore app that records the entrypoint."""
    app_mod = types.ModuleType("bedrock_agentcore")

    class App:
        def entrypoint(self, fn):
            self.fn = fn
            return fn

        def run(self):  # pragma: no cover
            raise RuntimeError("not in tests")

    app_mod.BedrockAgentCoreApp = App
    monkeypatch.setitem(sys.modules, "bedrock_agentcore", app_mod)
    sys.modules.pop("server", None)
    import server as module

    return module


def test_the_entrypoint_runs_the_task_with_the_runtime_io(server, monkeypatch):
    seen = {}

    def fake_handle(payload, *, transport, token, model, offload_for):
        seen.update(payload=payload, transport=type(transport).__name__, token=token)
        return {"type": "task_completed", "runId": payload["runId"], "status": "completed"}

    monkeypatch.setattr(server.task_run, "handle", fake_handle)
    out = server.invoke({"runId": "run-9"}, None)
    assert out["status"] == "completed"
    assert seen["payload"] == {"runId": "run-9"}
    assert seen["transport"] == "SigV4Transport"
    assert seen["token"] == server.MACHINE_TOKENS.token


def test_a_chat_stream_is_refused(server):
    # IAM inbound with protocol http only: chat runs are routed elsewhere.
    out = server.invoke({"runId": "run-9", "messages": [{"role": "user"}]}, None)
    assert out == {"type": "error", "error_code": "CHAT_NOT_SERVED", "runId": "run-9"}


def test_the_offload_writes_under_the_runs_own_prefix(server, monkeypatch):
    puts = []
    monkeypatch.setenv("RUN_STORE_BUCKET", "bucket-1")
    monkeypatch.setenv("RECORD_RUN_CONTENT", "true")
    monkeypatch.setattr(
        server, "_s3", lambda: types.SimpleNamespace(put_object=lambda **kw: puts.append(kw))
    )
    offload = server.offload_for({"tenantId": "t-1", "runId": "run-9"})
    assert offload(b"{}") == "agent-runs/t-1/run-9/events/1.json"
    assert puts[0]["Bucket"] == "bucket-1" and puts[0]["Key"] == "agent-runs/t-1/run-9/events/1.json"


def test_no_offload_without_a_bucket_or_tenant(server, monkeypatch):
    monkeypatch.delenv("RUN_STORE_BUCKET", raising=False)
    assert server.offload_for({"tenantId": "t-1", "runId": "r"}) is None


def test_the_manifest_declares_the_agentcore_contract():
    m = json.loads((ROOT / "agent-manifest.json").read_text())
    assert m["name"] == "langgraph-specialist" and m["version"] == ROOT.name
    assert m["runtime"] == "bedrock-agentcore" and m["architecture"] == "arm64"
    assert m["port"] == 8080 and m["entrypoint"] == "server.py"
    assert m["framework"] == "langgraph"


def test_the_image_is_arm64_on_8080_as_a_non_root_user():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "--platform=linux/arm64" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "USER agent" in dockerfile
    assert "requirements.txt" in dockerfile


def test_every_requirement_is_pinned_exactly():
    lines = [
        line.split("#")[0].strip() for line in (ROOT / "requirements.txt").read_text().splitlines()
    ]
    pins = [line for line in lines if line]
    assert pins and all("==" in p for p in pins), pins
    names = {p.split("==")[0] for p in pins}
    assert {"langgraph", "bedrock-agentcore", "boto3"} <= names


def test_shared_pins_match_the_interface_agent():
    def pins(path):
        out = {}
        for line in path.read_text().splitlines():
            line = line.split("#")[0].strip()
            if "==" in line:
                name, version = line.split("==")
                out[name] = version
        return out

    mine, theirs = pins(ROOT / "requirements.txt"), pins(STRANDS / "requirements.txt")
    for name in ("bedrock-agentcore", "boto3"):
        assert mine[name] == theirs[name], name


def test_the_caller_proof_module_is_the_shared_one():
    shared = ROOT.parents[3] / "layers/shared-utilities/python/shared_utilities/caller_proof.py"
    assert (ROOT / "src" / "caller_proof.py").read_text() == shared.read_text()


def test_the_c2_transport_sends_a_caller_proof(monkeypatch):
    from unittest.mock import MagicMock, patch

    import runtime_io
    from botocore.credentials import Credentials

    session = MagicMock()
    session.get_credentials.return_value = Credentials("AKIDEXAMPLE", "secret", "token")
    sent = {}

    class _Response:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return b"{}"

    def urlopen(request, timeout):
        sent.update({k.lower(): v for k, v in request.header_items()})
        return _Response()

    with (
        patch("boto3.Session", return_value=session),
        patch("urllib.request.urlopen", side_effect=urlopen),
    ):
        runtime_io.SigV4Transport("https://abc123.execute-api.us-east-1.amazonaws.com/v1").post(
            "/agents/runs/r1/events", {}, {}
        )
    assert sent["x-ml-caller-proof"].startswith("https://sts.us-east-1.amazonaws.com/?")
