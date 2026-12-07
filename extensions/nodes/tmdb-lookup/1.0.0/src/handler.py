"""TMDB Lookup node handler (1.1.1) — third-party metadata enrichment.

Searches The Movie Database (TMDB) for a movie or TV show by title (and
optionally year), fetches the top match's details + credits, and emits
structured metadata shaped for the ``update-asset-metadata`` node.

## Credential (what changed from 1.0.0)

1.0.0 read an ``INTEGRATION_SECRET_ARN`` variable the deploy step never set, and
fetched the secret itself — so it could not obtain a token in any deployed
environment. 1.1.0 uses the middleware:

* the deploy step binds the ``integration`` field and grants this node alone read on
  that one secret;
* ``ctx.credentials.require("integration")`` reads it (``NodeCredentialError`` if the
  field is unbound or the secret unreadable);
* ``ctx.external_http`` sends it to ``api.themoviedb.org`` only — the host the
  manifest declares — and the middleware scrubs it from logs, errors and outputs.

TMDB issues two credentials, and both authorise the v3 endpoints used here:

* the v4 **API Read Access Token** (a JWT) — sent as ``Authorization: Bearer``;
* the v3 **API Key** (32 hex characters) — TMDB accepts it ONLY as the ``api_key``
  query parameter (measured: 200 that way, 401 as a Bearer header).

Which one the tenant stored is read from its shape, so either works. A query-string
key is added per request by the middleware and removed from the URL it hands back.

The node writes NOTHING itself: no asset-service calls, no S3/Dynamo
writes. Match / no-match outcomes are surfaced via ``routing_key`` so the pipeline
graph can branch on the typed ``match`` / ``no_match`` handles.

Error classification is by exception class: ``NodeCredentialError`` (non-retryable
credential failure, including TMDB rejecting the token), ``NodeThrottledError``
(retryable, HTTP 429 after the client's own Retry-After retries), and
``TransientFetchError`` — a ``ConnectionError`` — for TMDB being unreachable or 5xx.
"""

from __future__ import annotations

import logging
import re
from typing import Any

try:
    from node_middleware import (
        NodeContext,
        NodeCredentialError,
        NodeInput,
        NodeOutput,
        NodeThrottledError,
        TransientFetchError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeCredentialError,
        NodeInput,
        NodeOutput,
        NodeThrottledError,
        TransientFetchError,
        node_handler,
    )


logger = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

_TMDB_API_BASE = "https://api.themoviedb.org/3"
_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/original"
#: The manifest field bound to the tenant's TMDB integration.
_INTEGRATION_FIELD = "integration"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
#: A v4 Read Access Token is a JWT: three base64url segments. A v3 key is plain hex.
_JWT_SHAPE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


def _auth_for(credential: Any) -> Any:
    """Bearer for a v4 Read Access Token; the ``api_key`` parameter for a v3 key."""
    if _JWT_SHAPE.match(credential.secret.strip()):
        return credential.as_bearer()
    return credential.as_query("api_key")


# ---------------------------------------------------------------------------
# {{path}} interpolation helpers (same contract as analyze-text)
# ---------------------------------------------------------------------------


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return None
    return current


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    """Substitute ``{{path.to.value}}`` references in a string against ``data``.

    Non-string values are returned unchanged.
    """
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


# ---------------------------------------------------------------------------
# TMDB calls
# ---------------------------------------------------------------------------


def _tmdb_get(ctx: NodeContext, path: str, params: dict[str, str], auth: Any) -> dict[str, Any]:
    """Call the TMDB API through ``ctx.external_http`` and classify failures by class.

    ``auth`` is the credential's placement (header or query); the middleware attaches
    it to ``api.themoviedb.org`` only. A 5xx or an unreachable host is retried by the
    client and surfaces as ``TransientFetchError`` (a ``ConnectionError``).
    """
    try:
        response = ctx.external_http.get(
            f"{_TMDB_API_BASE}{path}",
            params=params,
            auth=auth,
            accept="application/json",
            max_bytes=_MAX_RESPONSE_BYTES,
        )
    except TransientFetchError as exc:
        # The client already retried, honouring Retry-After. A rate limit that
        # outlasted that is throttling (its own retry policy), not an outage.
        if exc.status == 429:
            suffix = f" (Retry-After: {exc.retry_after})" if exc.retry_after else ""
            raise NodeThrottledError(f"tmdb-lookup: TMDB rate limit hit{suffix}") from None
        raise
    status = response.status
    if status == 429:
        retry_after = response.headers.get("retry-after")
        suffix = f" (Retry-After: {retry_after})" if retry_after else ""
        raise NodeThrottledError(f"tmdb-lookup: TMDB rate limit hit{suffix}")
    if status in (401, 403):
        # The client has already re-read the secret once in case it was rotated.
        # The TMDB error payload is not echoed (it can hint at credential shape).
        raise NodeCredentialError(f"tmdb-lookup: TMDB rejected the credential (HTTP {status})")
    if status >= 500:
        raise ConnectionError(f"tmdb-lookup: TMDB server error (HTTP {status})")
    if status >= 400:
        raise ValueError(f"tmdb-lookup: TMDB request failed (HTTP {status})")
    body = response.json()
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------------------
# Result shaping
# ---------------------------------------------------------------------------


def _shape_metadata(details: dict[str, Any], media_type: str) -> dict[str, Any]:
    """Shape TMDB details+credits into the update-asset-metadata contract."""
    if media_type == "tv":
        title = details.get("name")
        original_title = details.get("original_name")
        release_date = details.get("first_air_date")
    else:
        title = details.get("title")
        original_title = details.get("original_title")
        release_date = details.get("release_date")

    poster_path = details.get("poster_path")
    backdrop_path = details.get("backdrop_path")
    artwork: dict[str, str] = {}
    if poster_path:
        artwork["poster_url"] = f"{_TMDB_IMAGE_BASE}{poster_path}"
    if backdrop_path:
        artwork["backdrop_url"] = f"{_TMDB_IMAGE_BASE}{backdrop_path}"

    credits = details.get("credits") or {}
    cast = [
        {"name": member.get("name"), "character": member.get("character")}
        for member in (credits.get("cast") or [])[:10]
    ]

    return {
        "title": title,
        "original_title": original_title,
        "overview": details.get("overview"),
        "release_date": release_date,
        "genres": [g.get("name") for g in (details.get("genres") or [])],
        "cast": cast,
        "poster_path": poster_path,
        "backdrop_path": backdrop_path,
        "artwork": artwork,
        "vote_average": details.get("vote_average"),
        "popularity": details.get("popularity"),
        "original_language": details.get("original_language"),
    }


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Look up a title on TMDB and emit match / no_match structured data.

    Args:
        ctx: :class:`NodeContext`. The ``integration`` field is the tenant's TMDB
            integration, bound at deploy and read through ``ctx.credentials``.
        inputs: Upstream payload; ``data.title`` / ``data.name`` are the
            fallback title source and the root namespace for ``{{path}}``
            interpolation.

    Returns:
        A :class:`NodeOutput` routed to ``match`` (structured TMDB metadata)
        or ``no_match`` (query echo). The node performs no writes.
    """
    config = dict(ctx.config)
    data = inputs.data or {}

    title = _interpolate(config.get("title") or "", data).strip()
    if not title:
        fallback = data.get("title") or data.get("name") or ""
        title = str(fallback).strip()
    if not title:
        raise ValueError(
            "tmdb-lookup: no title to search — set the 'title' field or feed "
            "upstream data with a 'title'/'name' key",
        )

    year = str(_interpolate(config.get("year") or "", data)).strip()
    media_type = config.get("media_type") or "movie"
    if media_type not in ("movie", "tv"):
        raise ValueError(f"tmdb-lookup: unsupported media_type {media_type!r}")
    language = config.get("language") or "en-US"

    # Read on first use; the value never leaves the middleware except on a request
    # to api.themoviedb.org.
    auth = _auth_for(ctx.credentials.require(_INTEGRATION_FIELD))

    ctx.logger.info(
        "tmdb-lookup: searching TMDB",
        extra={
            "media_type": media_type,
            "title": title,
            "year": year or None,
            "language": language,
        },
    )

    search_params: dict[str, str] = {"query": title, "language": language}
    if year:
        # TMDB uses `year` for movie search and `first_air_date_year` for tv.
        search_params["year" if media_type == "movie" else "first_air_date_year"] = year

    search = _tmdb_get(ctx, f"/search/{media_type}", search_params, auth)
    results = search.get("results") or []

    if not results:
        ctx.logger.info(
            "tmdb-lookup: no TMDB match",
            extra={"title": title, "year": year or None, "media_type": media_type},
        )
        return NodeOutput(
            data={
                "outcome": "no_match",
                "query": {
                    "title": title,
                    "year": year or None,
                    "media_type": media_type,
                },
            },
            routing_key="no_match",
        )

    top = results[0]
    tmdb_id = top.get("id")
    details = _tmdb_get(
        ctx,
        f"/{media_type}/{tmdb_id}",
        {"append_to_response": "credits", "language": language},
        auth,
    )

    metadata = _shape_metadata(details, media_type)

    ctx.logger.info(
        "tmdb-lookup: matched",
        extra={"tmdb_id": tmdb_id, "media_type": media_type, "title": metadata["title"]},
    )

    return NodeOutput(
        data={
            "outcome": "match",
            "tmdb_id": tmdb_id,
            "media_type": media_type,
            "metadata": metadata,
        },
        routing_key="match",
    )
