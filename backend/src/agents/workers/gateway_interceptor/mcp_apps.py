"""MCP Apps and MCP-client hygiene for the external profile.

User-held MCP clients (Claude Desktop and claude.ai, Claude Code, Amazon Quick)
get, through the external gateway:

* the inline viewer ``ui://media-lake/player.html`` (``resources/list`` and
  ``resources/read``), bound to get_playback and show_assets through ``_meta.ui``, with
  the stream library it plays a live-source asset's segment window with inlined, and a
  content policy that admits the media domain and source stores' segment hosts;
* MCP tool annotations and titles from the spec's ``x-medialake-tool``;
* tool errors rewritten into short messages a model can act on;
* results scrubbed of storage and signed URLs, with the playback embed moved to
  ``_meta`` so the model never reads it;
* argument allowlists (update_asset) and the whole-asset comment subject.

Pure apart from the media-domain SSM read; identity is not this module's business
(the authorizer resolves the run's user).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)


def _client_families() -> dict[str, str]:
    """{cognito client id: family} from MCP_CLIENT_FAMILIES_JSON ({family: client id})."""
    try:
        mapping = json.loads(os.environ.get("MCP_CLIENT_FAMILIES_JSON") or "{}")
    except ValueError:
        mapping = {}
    return {str(v): str(k) for k, v in mapping.items()} if isinstance(mapping, dict) else {}


def family_of(client_id: str) -> str:
    """The MCP client family of a token's ``client_id`` (claude, claude-code, quick),
    ``external`` for the external public client, ``""`` otherwise."""
    if not client_id:
        return ""
    if client_id == os.environ.get("AGENTS_EXTERNAL_CLIENT_ID", ""):
        return "external"
    return _client_families().get(client_id, "")


def _tool_annotations() -> dict[str, dict]:
    """{tool name: {readOnly, destructive, idempotent, profile, title}} from the spec.

    ``tool_annotations.json`` beside this module holds ``{operationId: "<flags>|<title>"}``
    (flags r, d, i, p); a dict value is accepted as-is.
    """
    try:
        # The file ships beside this module (scripts/gen-tool-annotations.py writes it from
        # the gateway spec). An environment value, when set, still wins: tests and older
        # deployments use it. It moved out of the environment because Lambda caps all
        # variables at 4 KB together, and 52 tools overflowed it.
        env = os.environ.get("TOOL_ANNOTATIONS_JSON")
        if env:
            raw = json.loads(env)
        else:
            raw = json.loads((Path(__file__).with_name("tool_annotations.json")).read_text("utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for key, value in raw.items():
        name = key if "___" in key else f"medialake-api___{key}"
        if isinstance(value, dict):
            out[name] = value
        elif isinstance(value, str):
            flags, _, title = value.partition("|")
            out[name] = {
                "readOnly": "r" in flags,
                "destructive": "d" in flags,
                "idempotent": "i" in flags,
                "profile": "p" in flags,
                "title": title,
            }
    return out


# --- MCP Apps: the inline player ---------------------------------------
#: The UI resource get_playback renders in an MCP Apps host (Claude Desktop, claude.ai).
#: Tools bind to ``PLAYER_URI?v=<content hash>`` (``_player_uri()``): hosts cache UI
#: resources by URI across chats, and a fixed URI kept Claude Desktop on an old player
#: after a fix. Any ``PLAYER_URI`` read, versioned or not, is served the current player.
PLAYER_URI = "ui://media-lake/player.html"
PLAYER_MIME = "text/html;profile=mcp-app"
#: The tool the player renders, as the Gateway names it.
PLAYBACK_TOOL = "medialake-api___get_playback"
#: Tools the viewer renders, and whose ``data.embed`` it receives through ``_meta``:
#: get_playback (player + transcript) and show_assets (poster grid).
SHOW_ASSETS_TOOL = "medialake-api___show_assets"
VIEWER_TOOLS = frozenset({PLAYBACK_TOOL, SHOW_ASSETS_TOOL})
#: Read by the interface agent after show_assets. Without it the model sometimes ended the
#: turn on the cards ("I've put the video on screen") and never gave the answer it found.
CARDS_SHOWN_NOTE = (
    "The user now sees these assets as cards with a poster and a title only. The cards "
    "carry none of your findings: write your full answer to the user's question now."
)
#: Where the embed travels in a tool result: ``_meta``, which the host hands to the app
#: and keeps out of the model's context. The text the model reads never carries it.
EMBED_META_KEY = "media-lake/embed"

_PLAYER_HTML: str | None = None

#: The stream library: hls.js (MPEG-TS over Media Source Extensions), vendored
#: unmodified beside this module. The player plays a live-source asset's segment window
#: with it (``embed.tams``); a file asset never touches it. It is the full build, not the
#: light one, because a source whose video and audio are separate flows plays as a video
#: playlist with an alternate audio rendition, which the light build leaves out.
#:
#: It is its own UI resource (``HLS_URI``), not part of the player page. Inlined, it made
#: the page 596 KB, and Claude's first fetch of the page (cold) ran past what Claude
#: waits for: "There was a problem displaying content" until Retry. The player reads it
#: through the host (``resources/read``) only when it has a live window to play, checks
#: its SHA-256 against the digest written into the page, and only then runs it. No
#: script origin is needed.
HLS_URI = "ui://media-lake/hls.min.js"
HLS_MIME = "text/javascript"
#: Where the page takes the library's resource address and the digest of its text.
HLS_URI_PLACEHOLDER = "__HLS_URI__"
HLS_DIGEST_PLACEHOLDER = "__HLS_SHA256__"
HLS_FILE = "hls.min.js"
#: The vendored file's SHA-256 (``hls.js@1.6.15`` ``dist/hls.min.js``, the version the
#: frontend's lockfile pins for the Omakase player). A file that is not this one is
#: not served: the player then says it could not load and shows the link.
HLS_SHA256 = "413a83e2bb0c77ed0bf0be105d539d17ef45dfd984a0b13ecd3b14a901383938"

#: A non-ASCII character behind an odd number of backslashes: escaping the character
#: would turn ``\<char>`` into an escaped backslash and the letters ``uXXXX``.
_ESCAPED_NON_ASCII = re.compile(r"(?<!\\)(?:\\\\)*\\[^\x00-\x7f]")


def _ascii_js(text: str) -> str | None:
    """``text`` with every non-ASCII character written as a ``\\uXXXX`` escape, or
    ``None`` when that could change what the script means.

    The page is ASCII only (a host may load it without a charset), and the library
    holds a few non-ASCII characters (a byte-order mark inside a regular expression).
    An escape reads the same as the character in a string, a template, a regular
    expression and an identifier, which is everywhere minified code can hold one.
    """
    if text.isascii():
        return text
    if _ESCAPED_NON_ASCII.search(text):
        return None

    def escape(match: re.Match[str]) -> str:
        units = match.group(0).encode("utf-16-be")
        return "".join(
            f"\\u{int.from_bytes(units[i : i + 2], 'big'):04x}" for i in range(0, len(units), 2)
        )

    return re.sub(r"[^\x00-\x7f]", escape, text)


_HLS_JS: str | None = None


def _hls_js() -> str:
    """The stream library as inline-safe script text, or ``""`` when it is not usable."""
    global _HLS_JS
    if _HLS_JS is None:
        _HLS_JS = _read_hls_js()
    return _HLS_JS


def _read_hls_js() -> str:
    try:
        raw = Path(__file__).with_name(HLS_FILE).read_bytes()
    except OSError:
        logger.warning("player stream library missing")
        return ""
    if hashlib.sha256(raw).hexdigest() != HLS_SHA256:
        logger.warning("player stream library does not match its pinned hash")
        return ""
    # The source-map comment would make a host's devtools ask for a file that is not
    # there. ASCII only, like the page, and no closing script tag inside the script.
    text = re.sub(r"\n?//# sourceMappingURL=\S+\s*\Z", "\n", raw.decode("utf-8"))
    safe = _ascii_js(text)
    if safe is None or "</script" in safe.lower():
        logger.warning("player stream library is not inline-safe")
        return ""
    return safe


def _player_html() -> str:
    global _PLAYER_HTML
    if _PLAYER_HTML is None:
        with open(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "player.html"),
            encoding="utf-8",
        ) as f:
            # The page names the library's resource and the digest of the text it serves.
            lib = _hls_js()
            digest = hashlib.sha256(lib.encode("utf-8")).hexdigest() if lib else ""
            _PLAYER_HTML = (
                f.read()
                .replace(HLS_URI_PLACEHOLDER, _hls_uri() if lib else "", 1)
                .replace(HLS_DIGEST_PLACEHOLDER, digest, 1)
            )
    return _PLAYER_HTML


def _hls_uri() -> str:
    """``HLS_URI?v=<digest>``: a host keeps resources by URI, like the player's."""
    lib = _hls_js()
    return f"{HLS_URI}?v={hashlib.sha256(lib.encode('utf-8')).hexdigest()[:12]}"


def _is_hls_uri(uri: object) -> bool:
    return isinstance(uri, str) and (uri == HLS_URI or uri.startswith(HLS_URI + "?v="))


def _hls_resource(uri: str | None = None) -> dict:
    return {
        "uri": uri if _is_hls_uri(uri) else _hls_uri(),
        "mimeType": HLS_MIME,
        "text": _hls_js(),
    }


def ui_resource(uri: object) -> dict | None:
    """The UI resource this module serves at ``uri`` (the player or its library)."""
    if _is_player_uri(uri):
        return _player_resource(uri)  # type: ignore[arg-type]
    if _is_hls_uri(uri):
        return _hls_resource(uri)  # type: ignore[arg-type]
    return None


_MEDIA_ORIGIN: tuple[str, float] | None = None


def _media_origin() -> str:
    """``https://<media domain>``: the one origin the player's CSP admits.

    Read at runtime from SSM (UIStack writes the CloudFront domain after this stack
    deploys) and cached for five minutes. "" when unknown: the player then gets the
    host's default CSP and shows the link instead of playing.
    """
    global _MEDIA_ORIGIN
    import time

    if _MEDIA_ORIGIN is not None and time.monotonic() - _MEDIA_ORIGIN[1] < 300:
        return _MEDIA_ORIGIN[0]
    origin = ""
    name = os.environ.get("MEDIA_DOMAIN_SSM_PARAM", "")
    if name:
        try:
            import boto3

            value = boto3.client("ssm").get_parameter(Name=name)["Parameter"]["Value"].strip()
            if re.fullmatch(r"[A-Za-z0-9.-]+", value):
                origin = f"https://{value}"
        except Exception:  # noqa: BLE001 - degrade to "no inline playback", never fail the call
            logger.warning("media domain unavailable for the player CSP")
    _MEDIA_ORIGIN = (origin, time.monotonic())
    return origin


#: The hosts the player may FETCH from: where a source store's presigned segment URLs
#: point. A live-source asset's window is played from them with Media Source Extensions,
#: which reads each segment with a request (``connect-src``); a file asset is a plain
#: ``<video>`` and needs none. The default is the one Media Lake's own UI admits for the
#: same segments (``infra/constructs/edge/frontend_site.py``). A deployment whose stores
#: sit on known hosts can narrow it with ``MCP_PLAYER_SEGMENT_ORIGINS`` (space or comma
#: separated ``https`` origins, a leading ``*.`` allowed); an empty value admits none.
DEFAULT_SEGMENT_ORIGINS = ("https://*.amazonaws.com",)
_SEGMENT_ORIGIN = re.compile(r"https://(\*\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d{1,5})?")


def _segment_origins() -> list[str]:
    raw = os.environ.get("MCP_PLAYER_SEGMENT_ORIGINS")
    if raw is None:
        return list(DEFAULT_SEGMENT_ORIGINS)
    origins = [o for o in re.split(r"[\s,]+", raw.strip()) if o]
    # Anything that is not a plain https origin is dropped, never passed to a host that
    # would write it into a policy header.
    return [o for o in origins if _SEGMENT_ORIGIN.fullmatch(o)]


def _player_uri() -> str:
    import hashlib

    # The page and what it may fetch from: a host keeps a UI resource, with the policy
    # it was read with, by URI, so a change to either must be a new URI.
    material = _player_html() + "\n" + " ".join(_segment_origins())
    return f"{PLAYER_URI}?v={hashlib.sha256(material.encode()).hexdigest()[:12]}"


def _is_player_uri(uri: object) -> bool:
    return isinstance(uri, str) and (uri == PLAYER_URI or uri.startswith(PLAYER_URI + "?v="))


def _player_resource(uri: str | None = None) -> dict:
    origin = _media_origin()
    ui: dict = {"prefersBorder": True}
    if origin:
        # Images (poster) and media (video) from the media domain; requests only to the
        # segment hosts of source stores (a live-source asset's window).
        ui["csp"] = {"resourceDomains": [origin], "connectDomains": _segment_origins()}
    return {
        "uri": uri if _is_player_uri(uri) else _player_uri(),
        "mimeType": PLAYER_MIME,
        "text": _player_html(),
        "_meta": {"ui": ui},
    }


_UPSTREAM_ERROR_RE = re.compile(r"API request failed with status: (\d{3})(?: - (.*))?\Z", re.S)

#: Short, bounded messages per upstream status. The API's own envelope is already careful
#: (a 403 says "no access, or it doesn't exist"), but a model-facing message should name
#: what the user can do about it, and never carry a stack or a body it did not expect.
_STATUS_MESSAGES = {
    "401": "AUTHENTICATION_REQUIRED: your Media Lake sign-in is no longer valid. Reconnect and try again.",
    "403": "FORBIDDEN: your Media Lake account does not have permission for this, or the item does not exist. "
    "Ask a Media Lake administrator if you expected access.",
    "404": "NOT_FOUND: no such item. Check the id, for example by searching again.",
    "409": "CONFLICT: the item changed under you. Re-read it and retry.",
    "422": "INVALID_REQUEST: the arguments were refused by Media Lake.",
    "429": "RATE_LIMITED: too many requests. Wait a moment and retry.",
}

#: Fields removed from successful tool results for MCP clients. Representations are the
#: bulk of a search hit (about 20 of 24 KB) and the only place storage URIs appear.
# Media paths (thumbnailPath, proxyPath, ...) are relative routes the player signs for
# itself; an MCP client cannot use them and must not try to compose a URL from one.
_HYGIENE_DROP_KEYS = frozenset(
    {
        "representations",
        "components",
        "locations",
        "sourceUri",
        "docId",
        "thumbnailPath",
        "proxyPath",
    }
)
_STORAGE_URL_RE = re.compile(r"^(s3://|https?://\S*(X-Amz-|Signature=|Key-Pair-Id=|Policy=))", re.I)


def _normalise_error_text(text: str) -> str:
    """A tool error the model can act on, derived from the Gateway's DEBUG text."""
    m = _UPSTREAM_ERROR_RE.search(text or "")
    if not m:
        # Not an upstream HTTP error: the Gateway's own argument validation (which names
        # the bad field and is worth keeping whole), or a Gateway fault. Bounded either way.
        return " ".join((text or "The tool failed.").split())[:400]
    status, body = m.group(1), m.group(2) or ""
    detail = ""
    try:
        env = json.loads(body) if body else {}
        err = env.get("error") if isinstance(env, dict) else None
        if isinstance(err, dict):
            code, msg = err.get("code"), err.get("message")
            if status in ("400", "422") and isinstance(msg, str):
                # The API's own message leads: it already names the code and the fix
                # ("INVALID_TIME_RANGE: startMs=... is beyond the asset duration").
                return " ".join(msg.split())[:300]
            if status == "409" and isinstance(msg, str) and msg.strip():
                # A 409 is not always a lost race: "A prompt with slug 'x' already exists"
                # needs a different slug, and retrying it unchanged cannot work. The generic
                # "changed under you. Re-read it and retry" sent the model round that loop
                # three times on a test deployment. Keep the API's reason after the conflict prefix.
                return "CONFLICT: " + " ".join(msg.split())[:300]
            elif isinstance(code, str) and status not in _STATUS_MESSAGES:
                detail = f" ({code})"
    except ValueError:
        pass
    base = _STATUS_MESSAGES.get(status)
    if base is None:
        base = (
            "UPSTREAM_UNAVAILABLE: Media Lake could not complete the request. Try again shortly."
            if status.startswith("5")
            else f"REQUEST_FAILED: Media Lake answered {status}."
        )
    return base + detail


def _scrub(value, depth: int = 0):
    """Drop storage URIs and the bulky, URI-bearing fields from a tool result."""
    if depth > 40:
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _HYGIENE_DROP_KEYS:
                if k == "representations" and isinstance(v, list):
                    # Keep what a model can use: how many, and what they are for.
                    out["representationCount"] = len(v)
                    purposes = sorted(
                        {p for r in v if isinstance(r, dict) for p in (r.get("purposes") or [])}
                    )
                    if purposes:
                        out["representationPurposes"] = purposes
                continue
            out[k] = _scrub(v, depth + 1)
        return out
    if isinstance(value, list):
        return [_scrub(v, depth + 1) for v in value]
    if isinstance(value, str) and _STORAGE_URL_RE.match(value):
        return "[removed]"
    return value


#: Test seam: a dict here replaces the environment's annotations.
_TOOL_ANNOTATIONS: dict[str, dict] | None = None


def _annotate_tools(tools: list) -> list:
    """MCP annotations (and OpenAI's profile marker) from the spec's ``x-medialake-tool``.

    The Gateway emits none for OpenAPI targets. With them, clients prompt before a write,
    run read-only tools in parallel and repeat an idempotent call after a dropped
    connection. A tool the spec did not classify gets no annotation, which clients treat as
    "may write".
    """
    annotations = _TOOL_ANNOTATIONS if _TOOL_ANNOTATIONS is not None else _tool_annotations()
    out = []
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            out.append(tool)
            continue
        meta = annotations.get(tool["name"])
        if not isinstance(meta, dict):
            out.append(tool)
            continue
        tool = dict(tool)
        tool["annotations"] = {
            **(tool.get("annotations") or {}),
            "readOnlyHint": bool(meta.get("readOnly", False)),
            "destructiveHint": bool(meta.get("destructive", False)),
            "idempotentHint": bool(meta.get("idempotent", False)),
            "openWorldHint": False,
        }
        if isinstance(meta.get("title"), str) and meta["title"]:
            tool["annotations"]["title"] = meta["title"][:120]
            tool.setdefault("title", meta["title"][:120])
        if meta.get("profile"):
            tool["_meta"] = {**(tool.get("_meta") or {}), "openai/profile": True}
        out.append(tool)
    return out


def transform_response(request: dict, body: dict, *, mcp_client: bool) -> dict:
    """The MCP-client side of a gateway response.

    ``request`` is the JSON-RPC request body, ``body`` the gateway's response body, and
    ``mcp_client`` whether the caller is a user-held MCP client (the external profile).
    """
    body = body or {}
    result = body.get("result") if isinstance(body, dict) else None
    method = (request or {}).get("method")
    requested = ((request or {}).get("params") or {}).get("uri")
    if method == "resources/read" and _is_hls_uri(requested):
        return {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {"contents": [_hls_resource(requested)]},
        }
    if method == "resources/read" and _is_player_uri(requested):
        # The Gateway has no resource of its own to serve (an OpenAPI target exposes
        # none) and answers "Unknown tool"; this is the player, served from here.
        # Formatted into the message: the stdlib logger drops ``extra`` fields, which left
        # this line useless for telling a cached host from a current one.
        logger.info(
            "player resource read requested=%s current=%s stale=%s",
            requested,
            _player_uri(),
            requested not in (_player_uri(), PLAYER_URI),
        )
        return {
            "jsonrpc": "2.0",
            "id": body.get("id"),
            "result": {"contents": [_player_resource(requested)]},
        }
    if method == "resources/list" and isinstance(result, dict) and mcp_client:
        listed = [
            r
            for r in result.get("resources") or []
            if not _is_player_uri(r.get("uri")) and not _is_hls_uri(r.get("uri"))
        ]
        listed.append(
            {
                "uri": _player_uri(),
                "name": "media-lake-player",
                "mimeType": PLAYER_MIME,
                "description": "Inline player for get_playback results",
            }
        )
        if _hls_js():
            listed.append(
                {
                    "uri": _hls_uri(),
                    "name": "media-lake-player-stream-library",
                    "mimeType": HLS_MIME,
                    "description": "hls.js, read by the inline player to play a live source",
                }
            )
        return {**body, "result": {**result, "resources": listed}}
    if isinstance(result, dict) and isinstance(result.get("tools"), list):
        tools = _annotate_tools(result["tools"])
        if mcp_client:
            tools = [
                {**t, "_meta": {**(t.get("_meta") or {}), "ui": {"resourceUri": _player_uri()}}}
                if isinstance(t, dict) and t.get("name") in VIEWER_TOOLS
                else t
                for t in tools
            ]
        return {**body, "result": {**result, "tools": tools}}
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return body
    result = dict(result)
    result.pop("_meta", None)  # the DEBUG echo of the raw error
    if result.get("isError"):
        result["content"] = [
            {**c, "text": _normalise_error_text(c.get("text", ""))}
            if isinstance(c, dict) and c.get("type") == "text"
            else c
            for c in result["content"]
        ]
    elif mcp_client:
        content = []
        embed = None
        for c in result["content"]:
            if isinstance(c, dict) and c.get("type") == "text":
                try:
                    parsed = json.loads(c.get("text") or "")
                except ValueError:
                    content.append(c)
                    continue
                parsed, found = _lift_embed(parsed)
                embed = embed or found
                content.append({**c, "text": json.dumps(_scrub(parsed), separators=(",", ":"))})
            else:
                content.append(c)
        result["content"] = content
        # structuredContent is neither lifted nor scrubbed, so it never reaches an MCP
        # client: the Gateway does not emit it on 2025-03-26, and if a protocol upgrade
        # starts to, an embed or a storage URI must not slip past through it.
        result.pop("structuredContent", None)
        if embed is not None and ((request or {}).get("params") or {}).get("name") in VIEWER_TOOLS:
            result["_meta"] = {EMBED_META_KEY: embed}
    else:
        # Not an MCP client (the interface agent): an embed is never meant for it. The API
        # only issues one when X-MCP-Client is set, so this is belt and braces.
        result["content"] = [
            {**c, "text": json.dumps(_lift_embed(json.loads(c["text"]))[0], separators=(",", ":"))}
            if isinstance(c, dict)
            and c.get("type") == "text"
            and '"embed"' in (c.get("text") or "")
            and _is_json(c.get("text"))
            else c
            for c in result["content"]
        ]
        if ((request or {}).get("params") or {}).get("name") == SHOW_ASSETS_TOOL:
            result["content"] = [*result["content"], {"type": "text", "text": CARDS_SHOWN_NOTE}]
    return {**body, "result": result}


def _is_json(text: str | None) -> bool:
    try:
        json.loads(text or "")
        return True
    except ValueError:
        return False


def _lift_embed(parsed):
    """Remove ``data.embed`` from a get_playback envelope; return (envelope, embed)."""
    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get("data"), dict)
        and "embed" in parsed["data"]
    ):
        data = dict(parsed["data"])
        embed = data.pop("embed")
        return {**parsed, "data": data}, embed if isinstance(embed, dict) else None
    return parsed, None


#: Tools whose route accepts more fields than the tool offers. update_asset exposes
#: the title and the ``expectedRev`` the route requires; anything else a client
#: sends (for example a stale ``status`` or ``legal_hold``, which are separate commands)
#: is dropped here before the Gateway builds the request, whatever the Gateway does with
#: undeclared arguments.
_ARGUMENT_ALLOWLIST: dict[str, frozenset[str]] = {
    "medialake-api___update_asset": frozenset({"asset_id", "title", "expectedRev"}),
}


#: add_comment's text is the API field ``body``. When it is the ONLY body field, the
#: Gateway sends its value as the raw request body instead of ``{"body": ...}`` (seen
#: live: "Request body is not valid JSON" for a whole-asset comment, while a comment
#: with a subject worked). The whole asset is also an explicit subject, so it is
#: filled in here and the request always has two fields.
_COMMENT_TOOL = "medialake-api___add_comment"


def restrict_arguments(body: dict) -> dict:
    if not isinstance(body, dict) or body.get("method") != "tools/call":
        return body
    params = body.get("params") or {}
    args = params.get("arguments")
    if (
        params.get("name") == _COMMENT_TOOL
        and isinstance(args, dict)
        and not args.get("subject")
        and isinstance(args.get("asset_id"), str)
    ):
        args = {**args, "subject": {"kind": "asset", "assetId": args["asset_id"]}}
        body = {**body, "params": {**params, "arguments": args}}
        params = body["params"]
    allowed = _ARGUMENT_ALLOWLIST.get(params.get("name"))
    if allowed is None or not isinstance(args, dict):
        return body
    dropped = sorted(k for k in args if k not in allowed)
    if dropped:
        logger.warning("dropped undeclared arguments tool=%s keys=%s", params.get("name"), dropped)
    return {
        **body,
        "params": {**params, "arguments": {k: v for k, v in args.items() if k in allowed}},
    }
