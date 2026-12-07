"""http-request (1.3.1) — call an HTTPS API and use its response downstream.

* Every request goes through ``ctx.external_http``: https only, public addresses only
  (checked on every redirect hop, connection pinned to the checked address), a byte
  ceiling on the response, and 429/5xx retries within the step's deadline (5xx only
  for GET/HEAD — a retried POST could do its work twice).
* **Credential (1.2.0).** An optional ``auth`` integration, bound at deploy only when the
  integration is classified for ``http-request`` nodes (``credential_scope: node_type``).
  It travels only as ``auth=`` on ``ctx.external_http``: as a Bearer token, a named
  header, a named query parameter, or Basic auth (``authPlacement``). It goes to the
  integration's ``allowed_hosts`` when it lists any, otherwise to the host this step
  calls; ``external_http`` still drops it on a cross-origin redirect and refuses any
  request carrying a stored secret outside ``auth=`` (a key pasted into Headers).
* **OAuth 2.0 client credentials (1.3.0).** With an ``oauth2_client_credentials``
  integration, ``external_http`` exchanges the client id and secret at the integration's
  token URL and sends the access token, as a Bearer token or in a named header. The
  secret goes only to the token URL's host; the token is cached and renewed on a 401.
* Non-GET requests carry an ``Idempotency-Key`` stable per (execution, node instance,
  map item), so a retried step can be deduplicated by an API that supports the header.
* Only an allowlist of response headers is returned; ``Set-Cookie`` and anything that
  might carry a session never reach the step's output.
* **An echoed credential is redacted (1.3.1).** Some APIs send the caller's credential
  back (an echo or introspection endpoint, an error that quotes the request). The
  middleware refuses to write a credential to S3, so in 1.3.0 such a response failed
  the step. The body, the returned headers and every paged item now pass through the
  invocation's redactor first, so the value arrives as a ``secret://`` label instead.

**Pagination (1.1.0).** With ``paginate`` set and a GET, the node follows pages
(:mod:`pagination`: ``link_header``, ``next_url``, ``cursor``, ``page``; ``auto`` reads the
first response and picks one). Each page goes through the same SSRF checks and must stay
on the FIRST page's host. The items of every page are combined; the node stops at
``maxPages`` / ``maxItems`` and says why. The combined list is written to S3 under the
node's own artifact prefix (``items_uri``) and, when it fits, also returned inline
(``items``); either way it reaches the next step through S3, like every step output.

Outcomes (``domain.exclusive_outputs`` routes them): 2xx → ``success``. With Fail on
Error on (the default) a 4xx fails the step (``ValueError``, permanent) and a 5xx is
retried and then fails (``ConnectionError``); with it off they route to
``client_error`` / ``server_error``.
"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
from typing import Any

from medialake_node_core import redaction
from medialake_node_core.external_http import TransientFetchError
from pagination import detect, explicit, extract_items, next_request, with_items_path

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, NodeThrottledError, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodeThrottledError,
        node_handler,
    )

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
#: Response headers returned to the step. Anything else (cookies, auth echoes,
#: tracing internals) is dropped.
RETURNED_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "etag",
        "last-modified",
        "location",
        "retry-after",
        "x-request-id",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
        "link",
    }
)
#: Headers the node owns.
_RESERVED_HEADERS = frozenset({"host", "content-length", "accept-encoding"})
DEFAULT_MAX_RESPONSE_KB = 256
MAX_RESPONSE_KB = 4096
DEFAULT_MAX_PAGES = 10
MAX_PAGES = 100
DEFAULT_MAX_ITEMS = 1000
MAX_ITEMS = 50000
#: Items above this serialized size are returned only by ``items_uri``.
INLINE_ITEMS_BYTES = 128 * 1024


def idempotency_key(ctx: Any) -> str:
    """Stable per (execution, node instance, map item) — the same on every retry."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "") for name in ("execution_id", "instance_id", "chunk_index")
    )
    return "req_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


def _string_map(value: Any, name: str) -> dict[str, str]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"http-request: {name} must be key/value pairs")
    return {str(k): "" if v is None else str(v) for k, v in value.items()}


def build_request(config: dict[str, Any], key: str) -> dict[str, Any]:
    """The method, URL, query, headers and body to send. Pure."""
    method = str(config.get("method") or "GET").upper()
    if method not in METHODS:
        raise ValueError(f"http-request: method must be one of {', '.join(METHODS)}")
    url = str(config.get("url") or "").strip()
    if not url.startswith("https://"):
        raise ValueError("http-request: url must be an https:// URL")
    headers = {
        k: v
        for k, v in _string_map(config.get("headers"), "headers").items()
        if k.lower() not in _RESERVED_HEADERS
    }
    body: bytes | None = None
    raw = config.get("body")
    if method in {"GET", "DELETE"}:
        if raw not in (None, "", {}):
            raise ValueError(f"http-request: a {method} request does not send a body")
    else:
        if raw not in (None, ""):
            if isinstance(raw, str):
                body = raw.encode("utf-8")
                headers.setdefault("Content-Type", "text/plain; charset=utf-8")
            else:
                body = json.dumps(raw, separators=(",", ":"), default=str).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
        if not any(h.lower() == "idempotency-key" for h in headers):
            headers["Idempotency-Key"] = key
    return {
        "method": method,
        "url": url,
        "params": _string_map(config.get("query"), "query"),
        "headers": headers,
        "body": body,
    }


def _max_bytes(config: dict[str, Any]) -> int:
    raw = config.get("maxResponseKB")
    try:
        kb = DEFAULT_MAX_RESPONSE_KB if raw in (None, "") else int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("http-request: maxResponseKB must be a whole number") from exc
    if not 1 <= kb <= MAX_RESPONSE_KB:
        raise ValueError(f"http-request: maxResponseKB must be 1–{MAX_RESPONSE_KB}")
    return kb * 1024


def parse_body(raw: bytes, content_type: str, response_type: str) -> Any:
    """JSON when asked for, or when ``auto`` and the response says JSON; else text."""
    wants_json = response_type == "json" or (
        response_type == "auto" and "json" in content_type.lower()
    )
    if not raw:
        return None
    if wants_json:
        try:
            return json.loads(raw)
        except ValueError as exc:
            if response_type == "json":
                raise ValueError("http-request: the response is not JSON") from exc
    return raw.decode("utf-8", errors="replace")


AUTH_PLACEMENTS = ("bearer", "header", "query", "basic")
_AUTH_FIELD = "auth"


def build_auth(ctx: Any, config: dict[str, Any]) -> Any:
    """The ``auth=`` for every request, or ``None`` when no credential is bound."""
    credential = ctx.credentials.optional(_AUTH_FIELD) if ctx.credentials else None
    if credential is None:
        return None
    placement = str(config.get("authPlacement") or "bearer")
    name = str(config.get("authName") or "").strip()
    if placement not in AUTH_PLACEMENTS:
        raise ValueError(f"http-request: authPlacement must be one of {', '.join(AUTH_PLACEMENTS)}")
    if credential.oauth is not None:
        # Client credentials: the access token is what is sent, never the secret.
        if placement == "bearer":
            return credential.as_oauth2()
        if placement == "header" and name:
            if name.lower() in _RESERVED_HEADERS:
                raise ValueError(f"http-request: the credential cannot be sent as {name}")
            return credential.as_oauth2(name, prefix=str(config.get("authPrefix") or ""))
        raise ValueError(
            "http-request: an OAuth 2.0 credential is sent as a Bearer token or in a header "
            "you name"
        )
    if placement == "bearer":
        return credential.as_bearer()
    if placement == "basic":
        return credential.as_basic()
    if not name:
        raise ValueError(f"http-request: a {placement} credential needs Header or Parameter Name")
    if placement == "header":
        if name.lower() in _RESERVED_HEADERS:
            raise ValueError(f"http-request: the credential cannot be sent as {name}")
        return credential.as_header(name, prefix=str(config.get("authPrefix") or ""))
    return credential.as_query(name)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001
    config = dict(ctx.config)
    request = build_request(config, idempotency_key(ctx))
    auth = build_auth(ctx, config)
    if (
        auth is not None
        and any(k.lower() == auth.name.lower() for k in request["headers"])
        and auth.placement in ("header", "basic", "oauth2")
    ):
        raise ValueError(f"http-request: Headers also sets {auth.name}, which the credential sets")
    response_type = str(config.get("responseType") or "auto")
    fail_on_error = bool(config.get("failOnError", True))
    host = _host(request["url"])
    ctx.logger.info("http-request: calling", extra={"host": host, "method": request["method"]})
    try:
        response = ctx.external_http.request(
            request["method"],
            request["url"],
            params=request["params"] or None,
            headers=request["headers"],
            body=request["body"],
            auth=auth,
            accept="application/json, */*;q=0.5",
            max_bytes=_max_bytes(config),
        )
    except TransientFetchError as exc:
        status = getattr(exc, "status", None)
        if status == 429:
            raise NodeThrottledError(
                f"http-request: {host} rate-limited the call (HTTP 429)"
            ) from None
        if status is not None and status >= 500 and not fail_on_error:
            # A GET whose retries all answered 5xx: the client raises rather than
            # returning the last response, so there is no body to hand on.
            return NodeOutput(
                data=_data("server_error", status, host, {}, None), routing_key="server_error"
            )
        raise

    status = int(response.status)
    headers = {k.lower(): v for k, v in (response.headers or {}).items()}
    if not 200 <= status < 300 and fail_on_error:
        if status >= 500:
            raise ConnectionError(f"http-request: {host} failed (HTTP {status})")
        raise ValueError(f"http-request: {host} refused the call (HTTP {status})")
    returned = {k: v for k, v in headers.items() if k in RETURNED_HEADERS}
    content_type = headers.get("content-type", "")
    if 200 <= status < 300:
        body = parse_body(response.body, content_type, response_type)
        data = _data("success", status, host, returned, body)
        if request["method"] == "GET" and str(config.get("paginate") or "none") != "none":
            data.update(
                _paginate(ctx, config, request, response.url or request["url"], headers, body, auth)
            )
        return NodeOutput(data=data, routing_key="success")
    # An error page is rarely the JSON a success would be, so it is parsed leniently.
    body = parse_body(response.body, content_type, "auto")
    if status >= 500:
        return NodeOutput(
            data=_data("server_error", status, host, returned, body), routing_key="server_error"
        )
    return NodeOutput(
        data=_data("client_error", status, host, returned, body), routing_key="client_error"
    )


def _data(
    outcome: str, status: int, host: str, headers: dict[str, str], body: Any
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "status": status,
        "ok": outcome == "success",
        "host": host,
        # The remote can echo the credential back; it is redacted, not written (1.3.1).
        "headers": redaction.redact(headers),
        "body": redaction.redact(body),
    }


# ---------------------------------------------------------------------------
# Pagination (1.1.0)
# ---------------------------------------------------------------------------


def _bounded(config: dict[str, Any], key: str, default: int, maximum: int) -> int:
    raw = config.get(key)
    try:
        value = default if raw in (None, "") else int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"http-request: {key} must be a whole number") from exc
    if not 1 <= value <= maximum:
        raise ValueError(f"http-request: {key} must be 1–{maximum}")
    return value


def _paginate(
    ctx: Any,
    config: dict[str, Any],
    request: dict[str, Any],
    first_url: str,
    first_headers: dict[str, str],
    first_body: Any,
    auth: Any = None,
) -> dict[str, Any]:
    """Follow pages after a 2xx first page. Returns the fields added to the output."""
    max_pages = _bounded(config, "maxPages", DEFAULT_MAX_PAGES, MAX_PAGES)
    max_items = _bounded(config, "maxItems", DEFAULT_MAX_ITEMS, MAX_ITEMS)
    auto = str(config.get("paginate")) == "auto"
    try:
        style = explicit(config)
    except ValueError as exc:
        raise ValueError(f"http-request: {exc}") from None
    if style is None:
        style = detect(first_url, first_headers, first_body)
    style = with_items_path(style, str(config.get("itemsPath") or ""))
    first_host = _host(first_url)

    items: list[Any] = []
    url, headers, body = first_url, first_headers, first_body
    pages, stopped = 0, "last_page"
    while True:
        page_items = extract_items(body, style.items_path)
        if page_items is None:
            where = f"at '{style.items_path}'" if style.items_path else "to page through"
            raise ValueError(f"http-request: the response has no list {where}; set Items Path")
        pages += 1
        room = max_items - len(items)
        items.extend(page_items[:room])
        if len(page_items) > room:
            stopped = "max_items"
            break
        if style.mode == "none":
            break
        nxt = next_request(
            style,
            current_url=url,
            page_index=pages - 1,
            headers=headers,
            body=body,
            items=page_items,
        )
        if not nxt:
            break
        if pages >= max_pages:
            stopped = "max_pages"
            break
        if _host(nxt) != first_host:
            raise ValueError(
                f"http-request: page {pages + 1} points at {_host(nxt) or 'another host'}, "
                f"not {first_host}; paging stays on one host"
            )
        try:
            response = ctx.external_http.request(
                "GET",
                nxt,
                headers=request["headers"],
                accept="application/json, */*;q=0.5",
                max_bytes=_max_bytes(config),
                auth=auth,
            )
        except TransientFetchError as exc:
            raise ConnectionError(
                f"http-request: page {pages + 1} from {first_host}: {exc}"
            ) from None
        status = int(response.status)
        if not 200 <= status < 300:
            raise ConnectionError(
                f"http-request: page {pages + 1} from {first_host} answered HTTP {status}"
            )
        headers = {k.lower(): v for k, v in (response.headers or {}).items()}
        body = parse_body(response.body, headers.get("content-type", ""), "json")
        url = response.url or nxt

    # S3 is the channel between steps: the whole list goes to the node's own artifact
    # key, and the output also carries it inline only when it is small.
    items = redaction.redact(items)
    uri = ctx.s3.node_artifact_uri(ctx.instance_id, "items.json")
    ctx.s3.put_json(uri, {"items": items, "count": len(items)})
    inline = len(json.dumps(items, default=str).encode("utf-8")) <= INLINE_ITEMS_BYTES
    return {
        "items": items if inline else None,
        "items_inline": inline,
        "items_uri": uri,
        "count": len(items),
        "pages": pages,
        "stopped": stopped,
        "pagination": {
            "mode": style.mode,
            "detected": auto,
            "evidence": style.evidence if auto else "",
            "items_path": style.items_path,
        },
    }
