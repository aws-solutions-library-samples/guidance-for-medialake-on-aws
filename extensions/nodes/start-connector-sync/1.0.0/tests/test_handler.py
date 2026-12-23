"""start-connector-sync 1.0.0: what is sent, which outcome and port, and SELF_SYNC."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.connector_sync import SyncAlreadyRunning  # noqa: E402
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceDeniedError,
    ServiceRefusedError,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "node-manifest.json"
_MANIFEST = load_manifest(_MANIFEST_PATH)

ANSWER = {"connectorId": "c-1", "syncId": "s-1", "status": "running", "mode": "copy"}


class _S3:
    bucket = "data"
    execution_prefix = "executions/t1/p-1/exec-1/"

    def __init__(self, payload: Any = None):
        self.payload = payload
        self.reads: list[str] = []

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if self.payload is None:
            raise KeyError("missing")
        return self.payload


def _origin(connector_id: str | None) -> dict[str, Any]:
    if connector_id is None:
        return {"origin": {"kind": "manual"}, "params": {}}
    return {"origin": {"kind": "connector"}, "params": {"connectorId": connector_id}}


class _Calls(list):
    state: dict[str, Any]


@pytest.fixture
def calls(monkeypatch):
    log = _Calls()
    log.state = {"result": dict(ANSWER), "error": None}
    state = log.state

    def fake(http, connector_id, *, mode, source_ref=None):
        log.append({"connector_id": connector_id, "mode": mode, "source_ref": source_ref})
        if state["error"]:
            raise state["error"]
        return state["result"]

    monkeypatch.setattr(h, "start_connector_sync", fake)
    return log


def _ctx(origin: Any = None, **config) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_sync",
        correlation_id="c1",
        node_id="start-connector-sync",
        version="1.0.0",
        node_run_id="nr-1",
        config={"connector_id": "c-1", "mode": "copy", **config},
        logger=logging.getLogger("test-start-connector-sync"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    ctx.s3 = _S3(origin)
    ctx.http = object()
    return ctx


def _run(ctx: NodeContext):
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


def test_manual_run_starts(calls):
    out = _run(_ctx(_origin(None)))
    assert calls == [{"connector_id": "c-1", "mode": "copy", "source_ref": None}]
    assert out.data["sync"] == {
        "outcome": "started",
        "sync_id": "s-1",
        "connector_id": "c-1",
        "mode": "copy",
    }
    assert out.routing_key == "sync"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="sync")


def test_missing_trigger_payload_starts(calls):
    out = _run(_ctx(None))
    assert out.data["sync"]["outcome"] == "started"


def test_other_connector_run_starts(calls):
    out = _run(_ctx(_origin("c-2")))
    assert out.data["sync"]["outcome"] == "started"
    assert len(calls) == 1


def test_same_connector_run_is_self_sync_and_sends_nothing(calls):
    out = _run(_ctx(_origin("c-1")))
    assert calls == []
    assert out.data["sync"] == {
        "outcome": "SELF_SYNC",
        "sync_id": "",
        "connector_id": "c-1",
        "mode": "copy",
    }
    assert out.routing_key == "refused"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="refused")


def test_self_sync_applies_to_count_too(calls):
    out = _run(_ctx(_origin("c-1"), mode="count"))
    assert out.data["sync"]["outcome"] == "SELF_SYNC"
    assert calls == []


def test_source_ref_is_sent(calls):
    _run(_ctx(_origin(None), source_ref="src-9"))
    assert calls[0]["source_ref"] == "src-9"


def test_sync_already_running_is_a_port_not_a_failure(calls):
    calls.state["error"] = SyncAlreadyRunning(
        "busy", status_code=409, code="CONNECTOR_SYNC_RUNNING", details=None
    )
    out = _run(_ctx(_origin(None)))
    assert out.status == "completed"
    assert out.data["sync"]["outcome"] == "already_running"
    assert out.data["sync"]["sync_id"] == ""
    assert out.routing_key == "already_running"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="already_running")


def test_awaiting_setup_fails(calls):
    calls.state["error"] = ServiceRefusedError(
        "Connector is awaiting setup",
        status_code=409,
        code="CONNECTOR_AWAITING_SETUP",
        details=None,
    )
    with pytest.raises(ServiceRefusedError, match="awaiting setup"):
        _run(_ctx(_origin(None)))


def test_sync_mode_invalid_fails_with_the_routes_message(calls):
    calls.state["error"] = ServiceRefusedError(
        "count is not supported by this connector",
        status_code=400,
        code="SyncModeInvalid",
        details=None,
    )
    with pytest.raises(ServiceRefusedError, match="count is not supported"):
        _run(_ctx(_origin(None), mode="count"))


def test_denied_fails(calls):
    calls.state["error"] = ServiceDeniedError("no", status_code=403, code="FORBIDDEN", details=None)
    with pytest.raises(ServiceDeniedError):
        _run(_ctx(_origin(None)))


@pytest.mark.parametrize("mode", [None, "", "both", "COPY"])
def test_mode_is_required_and_checked_before_any_read_or_call(calls, mode):
    ctx = _ctx(_origin("c-1"))
    ctx.config["mode"] = mode
    with pytest.raises(NodePermanentError, match="mode"):
        _run(ctx)
    assert calls == []
    assert ctx.s3.reads == []


def test_connector_id_is_required(calls):
    ctx = _ctx(_origin(None))
    ctx.config["connector_id"] = "  "
    with pytest.raises(NodePermanentError, match="connector_id"):
        _run(ctx)
    assert calls == []


def test_dry_run_sends_nothing_but_still_checks_self_sync(calls):
    out = _run(_ctx(_origin(None), dry_run=True))
    assert calls == []
    assert out.data["sync"]["outcome"] == "dry_run"
    assert out.routing_key == "sync"
    out = _run(_ctx(_origin("c-1"), dry_run=True))
    assert out.data["sync"]["outcome"] == "SELF_SYNC"


def test_unreadable_trigger_payload_fails_the_step(calls):
    class _Denied(_S3):
        def get_json(self, uri):
            raise PermissionError("AccessDenied")

    ctx = _ctx(_origin(None))
    ctx.s3 = _Denied()
    with pytest.raises(PermissionError):
        _run(ctx)
    assert calls == []


def test_manifest_keys_match_the_loop_lint():
    manifest = json.loads(_MANIFEST_PATH.read_text())
    params = {p["name"]: p for p in manifest["parameters"]}
    assert {"connector_id", "mode"} <= set(params)
    assert params["mode"].get("required") is True
    assert "default" not in params["mode"]
    assert [o["value"] for o in params["mode"]["options"]] == ["count", "copy"]
    ports = {o["name"] for o in manifest["connections"]["outputs"]}
    assert ports == {"sync", "already_running", "refused", "failure"}
