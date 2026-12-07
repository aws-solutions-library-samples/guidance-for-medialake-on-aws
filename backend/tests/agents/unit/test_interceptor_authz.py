"""The gateway interceptor's decisions (tests first).

Pure decisions over plain facts: method classes and protocol versions, the run
binding, the reference headers by any spelling, per-call authorization against
the run's pinned tools read live, the per-target header values, list filtering
and failing closed. The handler (tests after) binds them to the run store.

"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import interceptor as ic  # noqa: E402

RUN = "run_abcdefgh1234"
OTHER = "run_zzzzzzzz9999"
ML = "medialake-api___search_assets"
SRV = "s-abcd2345___echo_headers"


def _run(**over):
    base = {
        "run_id": RUN,
        "tenant_id": "t-1",
        "kind": "chat",
        "status": "running",
        "actor_id": "u-1",
        "allowed_tools": [ML, "medialake-api___update_asset_details", SRV],
    }
    base.update(over)
    return ic.RunFacts(**base)


def _caller(**over):
    base = {"sub": "u-1", "tenant_id": "t-1", "client_id": "browser", "machine": False}
    base.update(over)
    return ic.Caller(**base)


def _call(method="tools/call", name=ML, headers=None, rpc_id=7):
    body = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if method == "tools/call":
        body["params"] = {"name": name, "arguments": {"q": "x"}}
    hdrs = {"X-ML-Run-Id": RUN, "Idempotency-Key": f"{RUN}:tc-1"}
    if headers is not None:
        hdrs = headers
    return ic.parse_request(hdrs, body)


def _live(**over):
    base = {
        ML: ic.ToolLive(),
        "medialake-api___update_asset_details": ic.ToolLive(),
        SRV: ic.ToolLive(),
    }
    base.update(over)
    return base


def test_method_classes_and_versions_BR8_6():
    assert ic.method_class("initialize") == "open"
    assert ic.method_class("notifications/cancelled") == "open"
    assert ic.method_class("tools/list") == "filtered"
    assert ic.method_class("resources/read") == "authorized"
    assert ic.method_class("tools/call") == "authorized"
    assert ic.method_class("tasks/get") == "refused"
    assert ic.method_class("sampling/createMessage") == "refused"
    assert ic.protocol_ok(None) and ic.protocol_ok("2025-06-18") and ic.protocol_ok("2026-07-28")
    assert not ic.protocol_ok("2024-11-05")
    d = ic.decide(_call(method="tasks/get"), _caller(), _run(), _live())
    assert (d.allow, d.code) == (False, "METHOD_NOT_ALLOWED")
    d = ic.decide(_call(method="ping", headers={}), _caller(), None, _live())
    assert d.allow and d.target is None


# ------------------------------------------------------------------ header names


def test_case_insensitive_matching_BR17_5():
    req = _call(headers={"x-ml-run-id": RUN, "IDEMPOTENCY-KEY": f"{RUN}:tc-1"})
    assert (req.run_id, req.idempotency_key) == (RUN, f"{RUN}:tc-1")
    d = ic.decide(req, _caller(), _run(), _live())
    assert d.allow
    # Two spellings of one name with different values: refused.
    req = _call(
        headers={"X-ML-Run-Id": RUN, "x-ml-run-id": OTHER, "Idempotency-Key": f"{RUN}:tc-1"}
    )
    d = ic.decide(req, _caller(), _run(), _live())
    assert (d.allow, d.code) == (False, "POLICY_DENIED")


# ------------------------------------------------------------------ run binding


def test_run_binding():
    # Chat: the token's sub and tenant are the run's actor and tenant.
    assert ic.decide(_call(), _caller(sub="u-2"), _run(), _live()).code == "ACTOR_MISMATCH"
    assert ic.decide(_call(), _caller(tenant_id="t-2"), _run(), _live()).code == "ACTOR_MISMATCH"
    # Task and child runs: the machine client, any actor.
    task = _run(kind="task", actor_id="pipeline-1")
    assert ic.decide(
        _call(), _caller(sub="m", client_id="machine", machine=True), task, _live()
    ).allow
    assert ic.decide(_call(), _caller(), task, _live()).code == "ACTOR_MISMATCH"
    # Only starting or running runs.
    assert ic.decide(_call(), _caller(), _run(status="starting"), _live()).allow
    assert ic.decide(_call(), _caller(), _run(status="completed"), _live()).code == "RUN_NOT_OPEN"
    assert ic.decide(_call(), _caller(), None, _live()).code == "RUN_NOT_OPEN"


def test_per_call_authorization():
    assert ic.decide(
        _call(name="medialake-api___delete_everything"), _caller(), _run(), _live()
    ).code == ("POLICY_DENIED")
    d = ic.decide(
        _call(name=SRV), _caller(), _run(), _live(**{SRV: ic.ToolLive(status="quarantined")})
    )
    assert d.code == "TOOL_QUARANTINED"
    for live in (
        ic.ToolLive(server_status="suspended"),
        ic.ToolLive(server_status="retired"),
        ic.ToolLive(health="unhealthy"),
        ic.ToolLive(status="retired"),
    ):
        assert (
            ic.decide(_call(name=SRV), _caller(), _run(), _live(**{SRV: live})).code
            == "POLICY_DENIED"
        )
    # A tool the live read cannot find is refused (fail closed).
    assert ic.decide(_call(name=SRV), _caller(), _run(), {}).code == "POLICY_DENIED"
    # Grant: a task run's grant narrows further.
    task = _run(kind="task", grant=[ML])
    machine = _caller(sub="m", client_id="machine", machine=True)
    assert ic.decide(_call(name=SRV), machine, task, _live()).code == "POLICY_DENIED"


def test_idempotency_rules_BR17_7():
    no_key = _call(headers={"X-ML-Run-Id": RUN})
    assert ic.decide(no_key, _caller(), _run(), _live()).code == "POLICY_DENIED"
    other = _call(headers={"X-ML-Run-Id": RUN, "Idempotency-Key": f"{OTHER}:tc-1"})
    assert ic.decide(other, _caller(), _run(), _live()).code == "POLICY_DENIED"
    # Other methods: optional, but when present it must name the bound run.
    listing = _call(method="tools/list", headers={"X-ML-Run-Id": RUN})
    assert ic.decide(listing, _caller(), _run(), _live()).allow
    bad = _call(method="tools/list", headers={"X-ML-Run-Id": RUN, "Idempotency-Key": f"{OTHER}:x"})
    assert ic.decide(bad, _caller(), _run(), _live()).code == "POLICY_DENIED"


def test_digests_for_third_party():
    d = ic.decide(_call(name=SRV), _caller(), _run(), _live())
    assert d.allow and d.target == "s-abcd2345"
    key = d.headers["Idempotency-Key"]
    assert key == hashlib.sha256(f"{RUN}:tc-1".encode()).hexdigest()
    assert RUN not in key and set(d.headers) == {"Idempotency-Key"}
    again = ic.decide(_call(name=SRV), _caller(), _run(), _live())
    assert again.headers["Idempotency-Key"] == key  # deterministic for a retry

    d = ic.decide(_call(name=ML), _caller(), _run(), _live())
    assert d.target == "medialake-api"
    assert d.headers["X-ML-Run-Id"] == RUN
    assert d.headers["Idempotency-Key"] == f"{RUN}:tc-1"
    assert "X-ML-Action-Id" not in d.headers


def test_overwrite_or_refuse():
    req = _call(
        headers={
            "x-ml-run-id": RUN,
            "Idempotency-Key": f"{RUN}:tc-1",
            "X-ML-Idempotency-Key": "client-value",
            "X-ML-Action-Id": "act-forged",
        }
    )
    # An X-ML-Action-Id that names no accepted action is refused.
    assert ic.decide(req, _caller(), _run(), _live()).code == "POLICY_DENIED"
    req = _call(
        headers={"x-ml-run-id": RUN, "idempotency-key": f"{RUN}:tc-1", "X-ML-Idempotency-Key": "c"}
    )
    d = ic.decide(req, _caller(), _run(), _live())
    assert d.allow
    names = [n.lower() for n in d.headers]
    assert names.count("x-ml-run-id") == 1 and names.count("idempotency-key") == 1
    assert "x-ml-idempotency-key" not in names
    assert "X-ML-Run-Id" in d.headers and "Idempotency-Key" in d.headers  # canonical spellings
    # A minted key on a method with no caller key: {runId}:{uuid}, digested for a server.
    d = ic.decide(
        _call(method="tools/list", headers={"X-ML-Run-Id": RUN}), _caller(), _run(), _live()
    )
    assert re.fullmatch(rf"{RUN}:[0-9a-f-]{{36}}", d.minted_key)


def test_filtered_discovery():
    result = {
        "tools": [
            {"name": ML},
            {"name": "medialake-api___delete_everything"},
            {"name": SRV},
            {"name": "s-other999___x"},
            {"name": "x_amz_bedrock_agentcore_search"},
        ]
    }
    kept = ic.filter_listing(
        "tools/list", result, _run(), _live(**{SRV: ic.ToolLive(server_status="suspended")})
    )
    assert [t["name"] for t in kept["tools"]] == [ML]
    # The gateway's built-in search result is filtered the same way.
    search = {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"tools": [{"name": ML}, {"name": "s-other999___x"}]}),
            }
        ]
    }
    out = ic.filter_search_result(search, _run(), _live())
    assert "s-other999___x" not in out["content"][0]["text"] and ML in out["content"][0]["text"]


def test_fail_closed():
    d = ic.fail_closed("tools/call")
    assert (d.allow, d.code) == (False, "POLICY_DENIED")
    assert ic.fail_closed("prompts/get").code == "POLICY_DENIED"
    # List methods may still answer (served from the signed discovery cache by the handler).
    assert (
        ic.fail_closed("tools/list").allow is False
        and ic.fail_closed("tools/list").code == "POLICY_DENIED"
    )
    assert ic.fail_closed("ping").allow is True


def test_error_result_shape():
    d = ic.decide(_call(name="medialake-api___nope"), _caller(), _run(), _live())
    result = ic.error_result(d, rpc_id=7)
    assert result["jsonrpc"] == "2.0" and result["id"] == 7
    assert result["result"]["isError"] is True
    assert result["result"]["structuredContent"]["code"] == "POLICY_DENIED"


# ------------------------------------------------------------------ RESPONSE hook


def test_response_hook_outcome_record():
    ok = ic.response_outcome(
        "tools/call", {"result": {"content": [{"type": "text", "text": "ok"}]}}, 200
    )
    assert ok == "succeeded"
    tool_err = ic.response_outcome("tools/call", {"result": {"isError": True, "content": []}}, 200)
    assert tool_err == "failed"
    assert ic.response_outcome("tools/call", {"error": {"code": -32000}}, 200) == "failed"
    assert ic.response_outcome("tools/call", {}, 502) == "failed"
    assert ic.response_outcome("tools/list", {"result": {}}, 200) is None


def test_approval_required_for_a_paused_effect():
    """A policy tool whose effect class is on the list pauses."""
    live = _live(
        **{
            "medialake-api___update_asset_details": ic.ToolLive(
                effect_class="write", approval_need="always"
            )
        }
    )
    d = ic.decide(_call(name="medialake-api___update_asset_details"), _caller(), _run(), live)
    assert (d.allow, d.code) == (False, "APPROVAL_REQUIRED")
    approved = _call(
        name="medialake-api___update_asset_details",
        headers={"X-ML-Run-Id": RUN, "Idempotency-Key": f"{RUN}:tc-1", "X-ML-Action-Id": "act-1"},
    )
    d = ic.decide(approved, _caller(), _run(), live, accepted_action="act-1")
    assert d.allow and d.headers["X-ML-Action-Id"] == "act-1"


def test_approvals_left_to_the_runtime_until_the_action_flow_lands():
    """Interim: the runtime asks before the call, so the interceptor does not pause it."""
    live = _live(
        **{
            "medialake-api___update_asset_details": ic.ToolLive(
                effect_class="write", approval_need="always"
            )
        }
    )
    d = ic.decide(
        _call(name="medialake-api___update_asset_details"),
        _caller(),
        _run(),
        live,
        enforce_approvals=False,
    )
    assert d.allow and "X-ML-Action-Id" not in d.headers
    # Every other check still applies.
    forged = _call(
        name="medialake-api___update_asset_details",
        headers={"X-ML-Run-Id": RUN, "Idempotency-Key": f"{RUN}:tc-1", "X-ML-Action-Id": "act-x"},
    )
    assert (
        ic.decide(forged, _caller(), _run(), live, enforce_approvals=False).code == "POLICY_DENIED"
    )


def test_the_gateway_search_tool_is_allowed_and_filtered_R_10():
    """SEMANTIC search is on: x_amz_bedrock_agentcore_search is the gateway's own
    tool, never pinned; it is allowed and its answer is filtered on the way back."""
    d = ic.decide(_call(name=ic.GATEWAY_SEARCH_TOOL), _caller(), _run(), _live())
    assert d.allow and d.target is None
    assert set(d.headers) == {"Idempotency-Key"} and RUN not in d.headers["Idempotency-Key"]


def test_the_registry_scan_lists_without_a_run():
    """ToolRegistry's scan lists a target's tools with the machine token and
    no run; the interceptor refused it as RUN_NOT_OPEN, so a new server validated
    with no tools. It is let through, unfiltered, for tools/list only."""
    machine = _caller(sub="m", client_id="machine", machine=True)
    listing = _call(method="tools/list", headers={})
    d = ic.decide(listing, machine, None, {})
    assert d.allow and d.target is None and ic.is_registry_scan(listing, machine)
    # A user token, or any other method, still needs a run.
    assert ic.decide(listing, _caller(), None, {}).code == "RUN_NOT_OPEN"
    assert ic.decide(_call(headers={}), machine, None, {}).code == "RUN_NOT_OPEN"


def test_a_refusal_in_a_media_lake_result_becomes_an_mcp_error_R_61():
    """Tool error: an MCP isError result with structuredContent { code, message }."""
    text = json.dumps(
        {
            "data": {
                "status": "refused",
                "error": {"code": "DELEGATION_DENIED", "message": "no agent"},
            }
        }
    )
    result = {"content": [{"type": "text", "text": text}]}
    lifted = ic.lift_refusal("medialake-api___delegate_to_capability", result)
    assert lifted["isError"] is True
    assert lifted["structuredContent"] == {"code": "DELEGATION_DENIED", "message": "no agent"}
    # A normal answer, or another target's, is left alone.
    ok = {"content": [{"type": "text", "text": json.dumps({"data": {"status": "started"}})}]}
    assert ic.lift_refusal("medialake-api___delegate_to_capability", ok) == ok
    assert ic.lift_refusal("s-abcd2345___x", result) == result
