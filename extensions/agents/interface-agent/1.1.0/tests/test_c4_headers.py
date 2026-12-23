"""The runtime's MCP client stamps each tools/call with its key.

The interceptor refuses a tools/call with no Idempotency-Key for the bound run
. The key is {runId}:{toolCallId}: the model's tool-use id rides in the
call's _meta from the MCP client to the transport, so a retry keeps its key.
"""

from __future__ import annotations

import json

import tools

RUN = "run_abc12345"


def _body(method, meta=None):
    params = {"name": "medialake-api___search_assets", "arguments": {}}
    if meta is not None:
        params["_meta"] = meta
    return json.dumps({"jsonrpc": "2.0", "id": 4, "method": method, "params": params}).encode()


def test_c4_header_delivery():
    key = tools._tool_call_key(RUN, _body("tools/call", {tools.TOOL_CALL_META_KEY: "tooluse_1"}))
    assert key == f"{RUN}:tooluse_1"
    assert tools._tool_call_key(RUN, _body("tools/list")) is None
    lost = tools._tool_call_key(RUN, _body("tools/call"))
    assert lost.startswith(f"{RUN}:x-") and lost != tools._tool_call_key(RUN, _body("tools/call"))


def test_the_auth_flow_sets_the_header():
    import httpx

    auth = tools._run_key_auth(RUN)
    request = httpx.Request(
        "POST", "https://gw/mcp", content=_body("tools/call", {tools.TOOL_CALL_META_KEY: "t-9"})
    )
    out = next(auth.auth_flow(request))
    assert out.headers["Idempotency-Key"] == f"{RUN}:t-9"
    plain = httpx.Request("POST", "https://gw/mcp", content=_body("initialize"))
    assert "Idempotency-Key" not in next(auth.auth_flow(plain)).headers


def test_both_transport_signatures_get_the_auth():
    seen = []

    def legacy(url, headers=None, auth=None):
        seen.append((headers, auth))
        return "t"

    tools._open_streamable_http(legacy, "https://gw", "jwt", run_id=RUN)
    headers, auth = seen[0]
    assert headers["X-ML-Run-Id"] == RUN and auth is not None
    seen.clear()
    tools._open_streamable_http(legacy, "https://gw", "jwt")
    assert seen[0][1] is None


def test_the_client_puts_the_tool_use_id_in_meta():
    calls = []

    class Base:
        def __init__(self, transport):
            self.transport = transport

        def call_tool_sync(self, tool_use_id, name, arguments=None, *args, **kwargs):
            calls.append(kwargs.get("meta"))

        async def call_tool_async(self, tool_use_id, name, arguments=None, *args, **kwargs):
            calls.append(kwargs.get("meta"))

    client = tools._run_mcp_client_class(Base)(lambda: None)
    client.call_tool_sync("tooluse_7", "x", {})
    import asyncio

    asyncio.run(client.call_tool_async("tooluse_8", "x", {}, meta={"other": 1}))
    assert calls == [
        {tools.TOOL_CALL_META_KEY: "tooluse_7"},
        {"other": 1, tools.TOOL_CALL_META_KEY: "tooluse_8"},
    ]
