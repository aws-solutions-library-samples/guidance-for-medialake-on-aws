"""Interceptor response and MCP Apps tests. ``handler`` is a small shim exposing the
interceptor surface over ``mcp_apps``: a token's client id is an MCP client when its family is known.
"""

import base64
import json

import pytest
from workers.gateway_interceptor import mcp_apps


def _jwt(claims: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"Bearer h.{body}.s"


def _client_id(headers: dict) -> str:
    auth = headers.get("authorization") or headers.get("Authorization") or ""
    try:
        part = auth.split(" ", 1)[1].split(".")[1]
        part += "=" * (-len(part) % 4)
        return str(json.loads(base64.urlsafe_b64decode(part)).get("client_id") or "")
    except (IndexError, ValueError):
        return ""


class _Handler:
    """The interceptor ``handler`` surface; names it does not define come from ``mcp_apps``."""

    __file__ = mcp_apps.__file__

    def __init__(self) -> None:
        object.__setattr__(self, "_FAMILY_BY_CLIENT_ID", {})

    def __getattr__(self, name):
        if name == "_restrict_arguments":
            return mcp_apps.restrict_arguments
        return getattr(mcp_apps, name)

    def __setattr__(self, name, value):
        if name == "_FAMILY_BY_CLIENT_ID":
            object.__setattr__(self, name, value)
        else:
            setattr(mcp_apps, name, value)

    def lambda_handler(self, event, _context):
        gw = (event.get("mcp") or {}).get("gatewayRequest") or {}
        resp = (event.get("mcp") or {}).get("gatewayResponse")
        if resp is None:
            return {
                "mcp": {
                    "transformedGatewayRequest": {
                        "body": mcp_apps.restrict_arguments(gw.get("body") or {})
                    }
                }
            }
        mcp_client = bool(self._FAMILY_BY_CLIENT_ID.get(_client_id(gw.get("headers") or {})))
        body = mcp_apps.transform_response(
            gw.get("body") or {}, resp.get("body") or {}, mcp_client=mcp_client
        )
        return {
            "mcp": {
                "transformedGatewayResponse": {
                    "body": body,
                    "statusCode": resp.get("statusCode", 200),
                }
            }
        }


handler = _Handler()


@pytest.fixture(autouse=True)
def _fresh_module_state(monkeypatch):
    monkeypatch.setattr(mcp_apps, "_TOOL_ANNOTATIONS", None)
    monkeypatch.setattr(mcp_apps, "_MEDIA_ORIGIN", None)


# --- RESPONSE: error normalisation and hygiene ----------------------------------------


def _response_event(result: dict, claims: dict | None = None) -> dict:
    headers = {"authorization": _jwt(claims)} if claims else {}
    return {
        "mcp": {
            "gatewayRequest": {
                "headers": headers,
                "body": {"jsonrpc": "2.0", "id": 2, "method": "tools/call"},
            },
            "gatewayResponse": {
                "statusCode": 200,
                "body": {"jsonrpc": "2.0", "id": 2, "result": result},
            },
        }
    }


def _run_response(result: dict, claims: dict | None = None) -> dict:
    out = handler.lambda_handler(_response_event(result, claims), None)
    return out["mcp"]["transformedGatewayResponse"]["body"]["result"]


def _debug_error(status: int, envelope: dict | None) -> dict:
    text = f"Client error: API request failed with status: {status}"
    if envelope is not None:
        text += " - " + json.dumps(envelope)
    return {
        "content": [{"type": "text", "text": text}],
        "_meta": {"debug": {"type": "text", "text": text}},
        "isError": True,
    }


def test_a_denied_write_becomes_an_actionable_message_and_the_debug_echo_is_dropped():
    env = {
        "success": False,
        "error": {
            "code": "FORBIDDEN",
            "message": "You don't have access to this resource, or it doesn't exist",
        },
    }
    r = _run_response(_debug_error(403, env))
    assert r["isError"] is True and "_meta" not in r
    assert r["content"][0]["text"].startswith(
        "FORBIDDEN: your Media Lake account does not have permission"
    )
    assert "administrator" in r["content"][0]["text"]


@pytest.mark.parametrize(
    ("status", "prefix"),
    [
        (401, "AUTHENTICATION_REQUIRED"),
        (404, "NOT_FOUND"),
        (429, "RATE_LIMITED"),
        (502, "UPSTREAM_UNAVAILABLE"),
        (418, "REQUEST_FAILED"),
    ],
)
def test_statuses_map_to_bounded_messages(status, prefix):
    r = _run_response(
        _debug_error(status, {"success": False, "error": {"code": "X", "message": "y" * 5000}})
    )
    text = r["content"][0]["text"]
    assert text.startswith(prefix) and len(text) < 500


def test_a_409_keeps_the_apis_reason():
    env = {
        "success": False,
        "error": {
            "code": "PROMPTS-026",
            "message": "A prompt with slug 'image-description-150' already exists in this tenant",
        },
    }
    text = _run_response(_debug_error(409, env))["content"][0]["text"]
    assert text.startswith("CONFLICT: ") and "already exists" in text
    # No API reason: the generic conflict message stays.
    bare = _run_response(_debug_error(409, None))["content"][0]["text"]
    assert bare.startswith("CONFLICT: the item changed under you")


def test_a_400_keeps_the_apis_message_for_the_model():
    env = {
        "success": False,
        "error": {
            "code": "SEARCH_002",
            "message": "none of the requested types is searched by this profile",
        },
    }
    text = _run_response(_debug_error(400, env))["content"][0]["text"]
    # The API's message leads; no generic "answered 400" prefix for the model to read past.
    assert text == "none of the requested types is searched by this profile"
    env["error"]["message"] = "INVALID_TIME_RANGE: startMs=9 is beyond the asset duration (2.0s)"
    assert _run_response(_debug_error(400, env))["content"][0]["text"].startswith(
        "INVALID_TIME_RANGE:"
    )


def test_an_unparseable_upstream_body_is_not_echoed():
    r = _run_response(_debug_error(500, None))
    assert r["content"][0]["text"].startswith("UPSTREAM_UNAVAILABLE")
    raw = {
        "content": [
            {
                "type": "text",
                "text": "Client error: API request failed with status: 500 - <html>stack trace here</html>",
            }
        ],
        "isError": True,
    }
    assert "stack" not in _run_response(raw)["content"][0]["text"]


def test_gateway_validation_errors_keep_their_detail_bounded():
    raw = {
        "content": [
            {
                "type": "text",
                "text": "ValidationException - Parameter validation failed: Invalid request parameters:\n- Missing required field(s): 'asset_id'",
            }
        ],
        "isError": True,
    }
    text = _run_response(raw)["content"][0]["text"]
    assert "asset_id" in text and "\n" not in text and len(text) <= 400


_HIT = {
    "data": {
        "items": [
            {
                "assetId": "a1",
                "title": "t",
                "proxyPath": "/media/proxy/tenant/default/x.mp4",
                "representations": [
                    {
                        "purposes": ["source/original"],
                        "technical": {"sourceUri": "s3://bucket/key.mp4"},
                        "components": [{"locations": [{"uri": "s3://b/k"}]}],
                    },
                    {"purposes": ["proxy/viewing"], "components": []},
                ],
                "docId": "internal",
                "metadata": {"speech.diarization": {"status": "completed"}},
            }
        ],
        "facets": [{"field": "asset.assetType"}],
    },
    "meta": {"requestId": "r"},
}


def _ok(payload: dict) -> dict:
    return {"isError": False, "content": [{"type": "text", "text": json.dumps(payload)}]}


def test_mcp_client_results_lose_representations_and_storage_uris(monkeypatch):
    monkeypatch.setattr(handler, "_FAMILY_BY_CLIENT_ID", {"cog-cc": "claude-code"})
    r = _run_response(_ok(_HIT), claims={"sub": "u", "client_id": "cog-cc"})
    body = json.loads(r["content"][0]["text"])
    item = body["data"]["items"][0]
    assert "representations" not in item and "docId" not in item
    assert item["representationCount"] == 2
    assert item["representationPurposes"] == ["proxy/viewing", "source/original"]
    # Media paths are routes the player signs for itself; a client has no use for them and
    # must not be tempted to build a URL from one.
    assert "proxyPath" not in item and "thumbnailPath" not in item
    assert item["metadata"]["speech.diarization"]["status"] == "completed"
    assert "s3://" not in r["content"][0]["text"]
    assert body["data"]["facets"] == [{"field": "asset.assetType"}]


def test_the_interface_agents_own_runtime_keeps_the_full_result(monkeypatch):
    monkeypatch.setattr(handler, "_FAMILY_BY_CLIENT_ID", {"cog-cc": "claude-code"})
    r = _run_response(_ok(_HIT), claims={"sub": "u", "client_id": "web-client"})
    assert "representations" in json.loads(r["content"][0]["text"])["data"]["items"][0]


def test_signed_urls_are_removed_wherever_they_appear(monkeypatch):
    monkeypatch.setattr(handler, "_FAMILY_BY_CLIENT_ID", {"cog-cc": "claude-code"})
    payload = {
        "data": {
            "url": "https://d.cloudfront.net/f.mp4?Policy=x&Key-Pair-Id=y&Signature=z",
            "link": "https://d.cloudfront.net/assets/a1?t=1",
        }
    }
    r = _run_response(_ok(payload), claims={"sub": "u", "client_id": "cog-cc"})
    body = json.loads(r["content"][0]["text"])
    assert body["data"]["url"] == "[removed]" and body["data"]["link"].startswith(
        "https://d.cloudfront.net/assets"
    )


def test_non_tool_results_pass_through_unchanged():
    event = {
        "mcp": {
            "gatewayRequest": {"headers": {}, "body": {}},
            "gatewayResponse": {
                "statusCode": 200,
                "body": {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "x"}]}},
            },
        }
    }
    out = handler.lambda_handler(event, None)
    assert out["mcp"]["transformedGatewayResponse"]["body"]["result"] == {"tools": [{"name": "x"}]}


def test_tools_list_gains_annotations_from_the_spec(monkeypatch):
    monkeypatch.setattr(
        handler,
        "_TOOL_ANNOTATIONS",
        {
            "medialake-api___get_asset": {
                "readOnly": True,
                "destructive": False,
                "idempotent": True,
            },
            "medialake-api___update_asset_details": {
                "readOnly": False,
                "destructive": False,
                "idempotent": True,
            },
            "medialake-api___get_context": {
                "readOnly": True,
                "destructive": False,
                "idempotent": True,
                "profile": True,
            },
        },
    )
    tools = [
        {"name": "medialake-api___get_asset"},
        {"name": "medialake-api___update_asset_details"},
        {"name": "medialake-api___get_context"},
        {"name": "x_amz_bedrock_agentcore_search"},
    ]
    event = {
        "mcp": {
            "gatewayRequest": {"headers": {}, "body": {"method": "tools/list"}},
            "gatewayResponse": {
                "statusCode": 200,
                "body": {"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}},
            },
        }
    }
    out = handler.lambda_handler(event, None)["mcp"]["transformedGatewayResponse"]["body"][
        "result"
    ]["tools"]
    by = {t["name"]: t for t in out}
    assert by["medialake-api___get_asset"]["annotations"]["readOnlyHint"] is True
    assert by["medialake-api___update_asset_details"]["annotations"] == {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
    assert by["medialake-api___get_context"]["_meta"] == {"openai/profile": True}
    assert (
        "annotations" not in by["x_amz_bedrock_agentcore_search"]
    )  # unclassified: clients treat as may-write


def test_the_shipped_spec_classifies_every_tool_and_marks_writes():
    import json as _json
    import pathlib

    spec = _json.loads(
        (
            pathlib.Path(__file__).resolve().parents[4]
            / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
        ).read_text()
    )
    ops = {
        op["operationId"]: (m, op)
        for ops in spec["paths"].values()
        for m, op in ops.items()
        if isinstance(op, dict) and "operationId" in op
    }
    unclassified = [k for k, (_, op) in ops.items() if "x-medialake-tool" not in op]
    assert not unclassified, unclassified
    writes = {k for k, (_, op) in ops.items() if not op["x-medialake-tool"]["readOnly"]}
    assert writes == {
        "update_asset_details",
        "run_workflow_on_asset",
        "invoke_model",
        "generate_image",
        "generate_video",
        "generate_audio",
        "save_generated_media",
        "create_collection",
        "add_to_collection",
        "remove_from_collection",
        "update_asset",
        "add_comment",
        # The delegation tool starts a child run.
        "delegate_to_capability",
        # Prompt tools for building pipelines by chat; each is approval-gated.
        "create_prompt",
        "update_prompt_draft",
        "publish_prompt",
        # Approval-gated, and the second destructive tool.
        "delete_pipeline",
    }
    assert {k for k, (_, op) in ops.items() if op["x-medialake-tool"]["destructive"]} == {
        "remove_from_collection",
        "delete_pipeline",
    }
    gets_marked_write = [
        k for k, (m, op) in ops.items() if m == "get" and not op["x-medialake-tool"]["readOnly"]
    ]
    assert not gets_marked_write
    assert ops["get_context"][1]["x-medialake-tool"].get("profile") is True


# --- MCP Apps: the inline player ---------------------------------------------------


def _mcp_event(method, params=None, *, response=None, mcp_client=True):
    claims = {"sub": "u", "client_id": "cog-cc" if mcp_client else "web"}
    token = "h." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".s"
    return {
        "mcp": {
            "gatewayRequest": {
                "headers": {"Authorization": f"Bearer {token}"},
                "body": {"jsonrpc": "2.0", "id": 9, "method": method, "params": params or {}},
            },
            "gatewayResponse": {
                "statusCode": 200,
                "body": response if response is not None else {"jsonrpc": "2.0", "id": 9},
            },
        }
    }


@pytest.fixture
def mcp_family(monkeypatch):
    monkeypatch.setattr(handler, "_FAMILY_BY_CLIENT_ID", {"cog-cc": "claude"})
    monkeypatch.setattr(handler, "_MEDIA_ORIGIN", ("https://media.example", 1e18))


def _resp_out(event):
    return handler.lambda_handler(event, None)["mcp"]["transformedGatewayResponse"]["body"]


def test_resources_read_serves_the_player_with_a_csp_for_the_media_domain_only(mcp_family):
    gw_error = {
        "jsonrpc": "2.0",
        "id": 9,
        "error": {"code": -32602, "message": "Unknown tool: ui://media-lake/player.html"},
    }
    out = _resp_out(
        _mcp_event("resources/read", {"uri": "ui://media-lake/player.html"}, response=gw_error)
    )
    (c,) = out["result"]["contents"]
    assert out["id"] == 9 and "error" not in out
    assert c["mimeType"] == "text/html;profile=mcp-app" and c["text"].lstrip().startswith(
        "<!doctype html>"
    )
    assert c["_meta"]["ui"]["csp"] == {
        "resourceDomains": ["https://media.example"],
        "connectDomains": [],
    }
    # Any other URI is left to the Gateway.
    other = _resp_out(
        _mcp_event("resources/read", {"uri": "file:///etc/passwd"}, response=gw_error)
    )
    assert other == gw_error


def test_tools_list_binds_get_playback_to_the_player_for_mcp_clients_only(mcp_family):
    tools = {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {
            "tools": [
                {"name": "medialake-api___get_playback"},
                {"name": "medialake-api___get_asset"},
            ]
        },
    }
    out = _resp_out(_mcp_event("tools/list", response=tools))
    by = {t["name"]: t for t in out["result"]["tools"]}
    uri = by["medialake-api___get_playback"]["_meta"]["ui"]["resourceUri"]
    assert uri == handler._player_uri() and uri.startswith("ui://media-lake/player.html?v=")
    assert "ui" not in (by["medialake-api___get_asset"].get("_meta") or {})
    agent = _resp_out(_mcp_event("tools/list", response=tools, mcp_client=False))
    assert all("ui" not in (t.get("_meta") or {}) for t in agent["result"]["tools"])


def _playback_result(embed):
    data = {"assetId": "a1", "status": "ready", "playerUrl": "https://ui.example/assets/a1"}
    if embed is not None:
        data["embed"] = embed
    return {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps({"data": data})}],
        },
    }


EMBED = {
    "videoUrl": "https://media.example/media/proxy/tenant/t/a.mp4?Policy=p&Signature=s&Key-Pair-Id=K",
    "posterUrl": "https://media.example/media/thumb/tenant/t/p.jpg?Policy=p&Signature=s&Key-Pair-Id=K",
    "mimeType": "video/mp4",
    "expiresAt": 1,
}


def test_the_embed_moves_to_meta_and_never_reaches_the_model(mcp_family):
    out = _resp_out(
        _mcp_event(
            "tools/call",
            {"name": "medialake-api___get_playback", "arguments": {}},
            response=_playback_result(EMBED),
        )
    )
    text = out["result"]["content"][0]["text"]
    assert "Signature" not in text and "embed" not in text and "media.example" not in text
    assert json.loads(text)["data"]["playerUrl"] == "https://ui.example/assets/a1"
    assert out["result"]["_meta"] == {"media-lake/embed": EMBED}


def test_an_embed_on_any_other_tool_or_for_the_agent_is_dropped(mcp_family):
    other = _resp_out(
        _mcp_event(
            "tools/call", {"name": "medialake-api___get_asset"}, response=_playback_result(EMBED)
        )
    )
    assert (
        "_meta" not in other["result"] and "Signature" not in other["result"]["content"][0]["text"]
    )
    agent = _resp_out(
        _mcp_event(
            "tools/call",
            {"name": "medialake-api___get_playback"},
            response=_playback_result(EMBED),
            mcp_client=False,
        )
    )
    assert (
        "_meta" not in agent["result"] and "Signature" not in agent["result"]["content"][0]["text"]
    )


def test_no_media_domain_means_no_csp_and_the_player_falls_back(monkeypatch):
    monkeypatch.setattr(handler, "_FAMILY_BY_CLIENT_ID", {"cog-cc": "claude"})
    monkeypatch.setattr(handler, "_MEDIA_ORIGIN", ("", 1e18))
    (c,) = _resp_out(_mcp_event("resources/read", {"uri": "ui://media-lake/player.html"}))[
        "result"
    ]["contents"]
    assert "csp" not in c["_meta"]["ui"]


def test_the_player_only_loads_what_it_is_handed():
    import pathlib

    html = (pathlib.Path(handler.__file__).with_name("player.html")).read_text()
    # No external script, style or font, and no fetch/XHR: the CSP declares no connect domains.
    assert "<script src" not in html and "<link" not in html and "@import" not in html
    assert "fetch(" not in html and "XMLHttpRequest" not in html and "innerHTML" not in html
    # Every URL it uses is https-checked, and the embed is read from _meta only.
    assert "safeHttps(embed.videoUrl)" in html and '"media-lake/embed"' in html
    assert (
        "ui/initialize" in html
        and "ui/notifications/initialized" in html
        and "ui/notifications/tool-result" in html
    )


def test_the_player_is_ascii_and_sized_from_its_width():
    import pathlib
    import re as _re

    html = (pathlib.Path(handler.__file__).with_name("player.html")).read_text()
    # ASCII only: a host that loads the HTML without a charset rendered an en dash as
    # mojibake ("0:18â€"0:32", seen in a srcdoc host).
    assert html.isascii()
    # Width + aspect ratio, capped by the host's containerDimensions, never a vh cap:
    # inside the frame vh is the frame's own (initially short) height, which kept the
    # video at a sliver in Claude Desktop.
    video_rule = _re.search(r"\n  video \{[^}]*\}", html).group(0)
    assert "vh" not in video_rule and "aspect-ratio" in video_rule
    assert "containerDimensions" in html and "--ar" in html


def test_the_player_uri_changes_with_the_player_and_old_uris_still_read(mcp_family, monkeypatch):
    """Hosts cache UI resources by URI; a content-hashed URI makes a new player a new
    resource. An old URI (or the bare one) still reads the current player."""
    v1 = handler._player_uri()
    monkeypatch.setattr(handler, "_PLAYER_HTML", handler._player_html() + "<!-- changed -->")
    v2 = handler._player_uri()
    assert v1 != v2
    for uri in (v1, "ui://media-lake/player.html"):
        (c,) = _resp_out(_mcp_event("resources/read", {"uri": uri}))["result"]["contents"]
        assert c["uri"] == uri and c["text"].endswith("<!-- changed -->")
    assert not handler._is_player_uri("ui://media-lake/player.html.evil")


def test_structured_content_never_reaches_an_mcp_client(mcp_family):
    """It is neither lifted nor scrubbed, so it is dropped: if a protocol upgrade makes the
    Gateway emit it, an embed or a storage URI must not slip past through it."""
    resp = _playback_result(EMBED)
    resp["result"]["structuredContent"] = {"data": {"embed": EMBED, "sourceUri": "s3://b/k"}}
    out = _resp_out(
        _mcp_event("tools/call", {"name": "medialake-api___get_playback"}, response=resp)
    )
    assert "structuredContent" not in out["result"]
    assert out["result"]["_meta"] == {"media-lake/embed": EMBED}


def test_show_assets_renders_in_the_viewer_and_its_posters_never_reach_the_model(mcp_family):
    tools = {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {"tools": [{"name": "medialake-api___show_assets"}]},
    }
    (t,) = _resp_out(_mcp_event("tools/list", response=tools))["result"]["tools"]
    assert t["_meta"]["ui"]["resourceUri"] == handler._player_uri()

    posters = {
        "posters": [
            {"assetId": "a1", "url": "https://media.example/media/thumb/tenant/t/p.jpg?Signature=s"}
        ],
        "expiresAt": 1,
    }
    data = {
        "items": [{"assetId": "a1", "title": "One", "status": "ready"}],
        "missing": [],
        "embed": posters,
    }
    resp = {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps({"data": data})}],
        },
    }
    out = _resp_out(
        _mcp_event("tools/call", {"name": "medialake-api___show_assets"}, response=resp)
    )
    text = out["result"]["content"][0]["text"]
    assert (
        "Signature" not in text
        and "embed" not in text
        and json.loads(text)["data"]["items"][0]["title"] == "One"
    )
    assert out["result"]["_meta"] == {"media-lake/embed": posters}


def test_the_transcript_rides_in_meta_not_in_the_model_text(mcp_family):
    embed = {**EMBED, "transcript": [{"s": 0, "e": 1, "t": "hello"}]}
    out = _resp_out(
        _mcp_event(
            "tools/call", {"name": "medialake-api___get_playback"}, response=_playback_result(embed)
        )
    )
    assert "hello" not in out["result"]["content"][0]["text"]
    assert out["result"]["_meta"]["media-lake/embed"]["transcript"] == [
        {"s": 0, "e": 1, "t": "hello"}
    ]


def test_the_viewer_handles_both_tools_and_plays_a_card_through_the_host():
    import pathlib

    html = (pathlib.Path(handler.__file__).with_name("player.html")).read_text()
    # The grid asks the host to call get_playback (the app never fetches), and falls back
    # to a chat message when the host does not proxy tool calls.
    assert (
        '"tools/call"' in html and "medialake-api___get_playback" in html and '"ui/message"' in html
    )
    assert "hostCapabilities.serverTools" in html
    # Posters only through an https-checked URL, quoted into CSS; text via textContent.
    assert "safeHttps(posters[item.assetId])" in html and "JSON.stringify(poster)" in html
    assert "innerHTML" not in html


def test_tools_carry_a_title_from_the_spec(monkeypatch):
    monkeypatch.setattr(
        handler,
        "_TOOL_ANNOTATIONS",
        {"medialake-api___get_asset": {"readOnly": True, "title": "Get an asset"}},
    )
    (t,) = handler._annotate_tools([{"name": "medialake-api___get_asset"}])
    assert t["annotations"]["title"] == "Get an asset" and t["title"] == "Get an asset"
    assert t["annotations"]["readOnlyHint"] is True


def test_the_compact_annotation_form_decodes(monkeypatch):
    monkeypatch.setenv(
        "TOOL_ANNOTATIONS_JSON",
        json.dumps({"get_context": "rip|Who you are", "update_asset_details": "i|Update details"}),
    )
    m = handler._tool_annotations()
    assert m["medialake-api___get_context"] == {
        "readOnly": True,
        "destructive": False,
        "idempotent": True,
        "profile": True,
        "title": "Who you are",
    }
    assert m["medialake-api___update_asset_details"]["readOnly"] is False


def test_the_viewer_refreshes_expired_links_once_through_the_host():
    """A chat reopened later redraws the stored tool result with its old signed links.
    The view re-asks the same tool with the same arguments (tools/call through the host)
    instead of failing, once per view so a broken link cannot loop, and falls back to a
    'ask Claude again' button when the host does not proxy tool calls."""
    import pathlib

    html = (pathlib.Path(handler.__file__).with_name("player.html")).read_text()
    assert "embed.expiresAt * 1000 < Date.now()" in html
    assert "if (refreshed || !canCallTools || !args) return false;" in html
    assert '"ui/notifications/tool-input"' in html and "toolArgs" in html
    assert "medialake-api___show_assets" in html and "Ask Claude for it again" in html


def test_update_asset_cannot_reach_fields_the_tool_does_not_offer():
    """The tool offers title and expectedRev; the REQUEST interceptor drops
    the rest (lifecycle and holds are separate commands)."""
    event = {
        "mcp": {
            "gatewayRequest": {
                "headers": {},
                "body": {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "medialake-api___update_asset",
                        "arguments": {
                            "asset_id": "a",
                            "title": "T",
                            "expectedRev": 3,
                            "legal_hold": True,
                            "status": "archived",
                        },
                    },
                },
            }
        }
    }
    out = handler.lambda_handler(event, None)["mcp"]["transformedGatewayRequest"]["body"]
    assert out["params"]["arguments"] == {"asset_id": "a", "title": "T", "expectedRev": 3}
    other = {
        **event["mcp"]["gatewayRequest"]["body"],
        "params": {
            "name": "medialake-api___update_asset_details",
            "arguments": {"asset_id": "a", "x": 1},
        },
    }
    assert handler._restrict_arguments(other) == other


def test_a_whole_asset_comment_carries_an_explicit_subject():
    """With ``body`` as its only body field the Gateway sent the text as the raw
    request body; the interceptor names the whole asset as the subject."""
    call = {
        "method": "tools/call",
        "params": {
            "name": "medialake-api___add_comment",
            "arguments": {"asset_id": "a", "body": "hi"},
        },
    }
    out = handler._restrict_arguments(call)["params"]["arguments"]
    assert out == {"asset_id": "a", "body": "hi", "subject": {"kind": "asset", "assetId": "a"}}
    moment = {
        "kind": "asset_segment",
        "assetId": "a",
        "extent": {"kind": "time_point", "time": {"value": 1, "rate": 1}},
    }
    call["params"]["arguments"]["subject"] = moment
    assert handler._restrict_arguments(call)["params"]["arguments"]["subject"] == moment


def test_the_interface_agent_is_told_the_cards_are_not_the_answer(mcp_family):
    """Test deployment: after show_assets the assistant sometimes wrote only "the card above shows"."""
    cards = {"data": {"items": [{"assetId": "a1", "title": "t.mp4"}], "missing": []}}
    response = {
        "jsonrpc": "2.0",
        "id": 9,
        "result": {"content": [{"type": "text", "text": json.dumps(cards)}]},
    }
    out = _resp_out(
        _mcp_event(
            "tools/call",
            {"name": "medialake-api___show_assets", "arguments": {"assetIds": ["a1"]}},
            response=response,
            mcp_client=False,
        )
    )
    texts = [c["text"] for c in out["result"]["content"]]
    assert json.loads(texts[0]) == cards
    assert texts[1] == mcp_apps.CARDS_SHOWN_NOTE


def test_other_tools_and_mcp_clients_get_no_cards_note(mcp_family):
    ok = {"jsonrpc": "2.0", "id": 9, "result": {"content": [{"type": "text", "text": "{}"}]}}
    for name, client in (
        ("medialake-api___search_assets", False),
        ("medialake-api___show_assets", True),
    ):
        out = _resp_out(
            _mcp_event(
                "tools/call", {"name": name}, response=json.loads(json.dumps(ok)), mcp_client=client
            )
        )
        assert all("cards carry none" not in c.get("text", "") for c in out["result"]["content"])
