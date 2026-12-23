"""vector-search 1.0.0 — the nearest indexed items to a vector, through a vector route.

One ``POST /indexes/vector-routes/{alias}/query`` with ``{vector, k, assetIds?}``. The
route takes nothing else, so the two filters are done here:

- ``min_score`` drops hits that score below it.
- ``exclude_self`` drops every hit on the run's subject asset. The node asks for one more
  hit than ``top_k`` so a single self hit does not shorten the list. A subject with
  several matching segments can still leave fewer than ``top_k`` hits: the node returns
  what is left and never pads.

Hits keep the route's own fields (camelCase, as the service sends them); ``items`` is the
shared items form built with ``to_items``. The route alias is plain text because the
route list (``GET /indexes/vector-routes``) answers 403 to tenant users. The node acts as
the ``pipeline-node`` service, which holds ``platform.indexes:read``; the route scopes the
query to the caller's tenant.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
from typing import Any
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import error_for_response  # noqa: E402
from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from medialake_node_core.targets import to_items  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler", "parse_vector"]

logger = logging.getLogger(__name__)

SERVICE = "indexes"
DEFAULT_TOP_K = 10
MAX_TOP_K = 100
#: The route's own ``assetIds`` limit.
MAX_ASSET_IDS = 100


def _json_or_value(value: Any, name: str) -> Any:
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise NodePermanentError(f"{name} is not a JSON list: {exc}") from exc
    return value


def parse_vector(value: Any) -> list[float]:
    """The query vector as floats; empty or non-numeric fails the step."""
    value = _json_or_value(value, "vector")
    if not isinstance(value, list) or not value:
        raise NodePermanentError("vector is empty: wire a list of numbers into it.")
    out: list[float] = []
    for number in value:
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise NodePermanentError(f"vector holds a non-number: {number!r}.")
        if not math.isfinite(number):
            raise NodePermanentError(f"vector holds a non-finite number: {number!r}.")
        out.append(float(number))
    return out


def _top_k(value: Any) -> int:
    if value in (None, ""):
        return DEFAULT_TOP_K
    try:
        top_k = int(value)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"top_k must be a whole number, got {value!r}.") from exc
    if not 1 <= top_k <= MAX_TOP_K:
        raise NodePermanentError(f"top_k must be 1 to {MAX_TOP_K}, got {top_k}.")
    return top_k


def _asset_ids(value: Any) -> list[str] | None:
    """``None`` when not set (no filter); a list, possibly empty, when given.

    Given but empty means no asset matches, the same rule as an empty ``items``: never
    "every asset".
    """
    value = _json_or_value(value, "asset_ids")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise NodePermanentError("asset_ids must be a list of asset ids.")
    ids = list(dict.fromkeys(v.strip() for v in value if v.strip()))
    if len(ids) > MAX_ASSET_IDS:
        raise NodePermanentError(f"asset_ids holds {len(ids)} ids; at most {MAX_ASSET_IDS}.")
    return ids


def _min_score(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"min_score must be a number, got {value!r}.") from exc


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Query the route, apply the node-side filters, and return hits and items."""
    config = ctx.config or {}
    alias = str(config.get("routeAlias") or "").strip()
    if not alias:
        raise NodePermanentError("routeAlias is empty: name the vector route to query.")
    vector = parse_vector(config.get("vector"))
    top_k = _top_k(config.get("top_k"))
    asset_ids = _asset_ids(config.get("asset_ids"))
    min_score = _min_score(config.get("min_score"))
    exclude_self = read_flag(config, "exclude_self")
    self_ids = set(ctx.subject_asset_ids or [])
    if exclude_self and not self_ids:
        raise NodePermanentError("exclude_self is on, but the run has no subject asset.")

    if asset_ids == []:
        (ctx.logger or logger).info("VECTOR_SEARCH_SERVED", extra={"alias": alias, "hit_count": 0})
        return NodeOutput(
            data={
                "alias": alias,
                "route_id": None,
                "strategy": None,
                "dimension": None,
                "hits": [],
                "hit_count": 0,
                "items": [],
                "excluded_self": 0,
                "below_min_score": 0,
            }
        )
    body: dict[str, Any] = {"vector": vector, "k": top_k + 1 if exclude_self else top_k}
    if asset_ids:
        body["assetIds"] = asset_ids
    response = ctx.http.post(
        service_url(ServicePaths.INDEXES, f"vector-routes/{quote(alias, safe='')}/query"),
        json=body,
    )
    if not 200 <= response.status_code < 300:
        raise error_for_response(response, service=SERVICE, action=f"query route '{alias}'")
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
        raise NodePermanentError(f"indexes: route '{alias}' answered without a hits list.")

    returned = [hit for hit in data["hits"] if isinstance(hit, dict)]
    hits = returned
    if exclude_self:
        hits = [hit for hit in hits if hit.get("assetId") not in self_ids]
    excluded_self = len(returned) - len(hits)
    if min_score is not None:
        hits = [hit for hit in hits if float(hit.get("score") or 0.0) >= min_score]
    below_min_score = len(returned) - excluded_self - len(hits)
    hits = hits[:top_k]

    (ctx.logger or logger).info(
        "VECTOR_SEARCH_SERVED",
        extra={
            "alias": alias,
            "k": body["k"],
            "returned": len(returned),
            "hit_count": len(hits),
            "excluded_self": excluded_self,
            "below_min_score": below_min_score,
        },
    )
    return NodeOutput(
        data={
            "alias": str(data.get("alias") or alias),
            "route_id": data.get("routeId"),
            "strategy": data.get("strategy"),
            "dimension": data.get("dimension"),
            "hits": hits,
            "hit_count": len(hits),
            "items": to_items(hits),
            "excluded_self": excluded_self,
            "below_min_score": below_min_score,
        }
    )
