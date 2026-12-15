"""Batch resolve endpoint.

POST /assets/resolve        — resolve many asset references in one call

Two body forms, discriminated by which list is present (exactly one):

* ``requests`` — the REPRESENTATION resolver: "which of these assets can this pipeline run
  on, and where are the bytes". Per-item decisions below.
* ``refs`` — the REFERENCE resolver: platform ``Ref``s (an asset, or an
  asset segment = asset + extent) to a display projection and, on request, the metadata
  that describes the referenced place — the asset-whole namespaces and every lane row
  overlapping the extent, from one block or many. See ``domain.ref_resolution``.

Representation form::

    {
      "accepts": ["proxy/viewing", "source/original"],
      "components": "primary",
      "sign": false,
      "requests": [{"assetId": "...", "constraints": {...}}, ...]
    }

``accepts`` / ``components`` / ``sign`` are batch-level because the caller asking
"which of these assets can this pipeline run on?" is asking one question about many
assets. Per-item ``constraints`` remain per-item.

Returns HTTP 207 with per-item results. **Each item reports its own decision** —
``resolved``, ``no_match``, ``archived``, ``ambiguous`` or ``denied``. It does NOT
collapse every non-resolution into one "pending", which it used to: an asset whose
essence is in Glacier, one that was never given a proxy, and one the caller is not
entitled to read need three different actions, and a single ``pending`` told a caller
to wait for two things that were never going to arrive.

IMPORTANT — route specificity:
  Powertools APIGatewayRestResolver matches literal path segments before parametric
  ones, so ``POST /assets/resolve`` (this handler) wins over
  ``POST /assets/<asset_id>/resolve`` regardless of registration order. We register
  this route BEFORE resolve_asset in handler.py as an extra safeguard.
"""

from __future__ import annotations

import json
import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.ref_resolution import (
    DEFAULT_MAX_LANES_PER_REF,
    DEFAULT_MAX_ROWS_PER_LANE,
    resolve_ref,
)
from domain.resolve_request import ComponentsMode, ResolveRequest
from domain.resolve_service import resolve
from handler import app, tracer
from infra.lane_repository import LaneRepository
from infra.repositories import AssetRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.refs import RefError, parse_ref, ref_key

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
#: Segment lanes (chunk-keyed, same table): the ``segmentMetadata`` overlay reads them.
_lanes = LaneRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class BatchResolveItemRequest(BaseRequest):
    asset_id: str = Field(alias="assetId")
    constraints: dict = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class BatchResolveRequest(BaseRequest):
    accepts: list[str]
    requests: list[BatchResolveItemRequest]
    components: ComponentsMode = ComponentsMode.PRIMARY
    #: Defaults to False: the common batch caller is checking eligibility across many
    #: assets and does not want to pay to mint a URL per asset, nor hold URLs whose
    #: expiry it does not control.
    sign: bool = False

    @field_validator("accepts")
    @classmethod
    def _accepts_are_registered(cls, value: list[str]) -> list[str]:
        from domain.purposes import UnknownPurposeError, expand_accepts

        try:
            expand_accepts(value)
        except UnknownPurposeError as exc:
            raise ValueError(str(exc)) from exc
        return value


#: Refs per request. Planned as a deploy-config setting; until that lands the default
#: is read from the environment so an operator can still size it per environment.
MAX_RESOLVE_REFS = int(os.environ.get("MAX_RESOLVE_REFS", "100"))
MAX_RESOLVE_ROWS_PER_LANE = int(
    os.environ.get("MAX_RESOLVE_ROWS_PER_LANE", str(DEFAULT_MAX_ROWS_PER_LANE))
)
MAX_RESOLVE_LANES_PER_REF = int(
    os.environ.get("MAX_RESOLVE_LANES_PER_REF", str(DEFAULT_MAX_LANES_PER_REF))
)

_INCLUDES = frozenset({"display", "assetMetadata", "segmentMetadata"})


class RefResolveRequest(BaseRequest):
    """The ``refs`` body form.

    ``refs`` are validated one at a time in the handler rather than by a Pydantic field
    type, so a malformed ref is reported as ITS OWN 207 item (``decision: invalid``) and
    the rest of the batch still resolves — the same per-item promise the ``requests``
    form makes.
    """

    refs: list[dict]
    include: list[str] = Field(default_factory=lambda: ["display"])
    #: ``"all"`` or a list of namespaces to overlay; absent means all.
    namespaces: list[str] | str | None = None
    alias: str = "production"
    #: Explicit lane versions (replay). Mutually exclusive with a non-default ``alias``.
    versions: dict[str, int] | None = None

    model_config = {"populate_by_name": True}

    @field_validator("include")
    @classmethod
    def _known_includes(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - _INCLUDES)
        if unknown:
            raise ValueError(f"unknown include(s): {', '.join(unknown)}")
        return value

    @field_validator("alias")
    @classmethod
    def _alias_vocabulary(cls, value: str) -> str:
        if value not in ("production", "candidate"):
            raise ValueError("alias must be 'production' or 'candidate'")
        return value


def _may_read_assets(ctx) -> bool:
    """The caller's ``assets:read``. The edge already requires it for this route, so this
    is the same check made per ref: an unknown authority reads nothing."""
    check = getattr(ctx, "has_permission", None)
    try:
        return bool(check("assets:read")) if callable(check) else False
    except Exception:  # noqa: BLE001 - unknown authority fails closed
        return False


def _resolve_refs(body: RefResolveRequest, ctx) -> list[dict]:
    if len(body.refs) > MAX_RESOLVE_REFS:
        raise BadRequestError(
            f"at most {MAX_RESOLVE_REFS} refs per request; received {len(body.refs)}"
        )
    if body.versions and body.alias != "production":
        raise BadRequestError("pass either alias or versions, not both")
    namespaces: set[str] | None
    if body.namespaces is None or body.namespaces == "all":
        namespaces = None
    elif isinstance(body.namespaces, list):
        namespaces = {ns for ns in body.namespaces if ns}
    else:
        raise BadRequestError("namespaces must be 'all' or a list of namespace ids")
    include = set(body.include)
    can_read = _may_read_assets(ctx)

    results: list[dict] = []
    for raw in body.refs:
        try:
            ref = parse_ref(raw)
        except RefError as exc:
            results.append(
                {
                    "ref": raw,
                    "decision": "invalid",
                    "error": {"code": "REF_INVALID", "reason": str(exc)},
                }
            )
            continue
        try:
            resolution = resolve_ref(
                _repository,
                ref,
                tenant_id=ctx.tenant_id,
                lanes=_lanes,
                include=include,  # type: ignore[arg-type]
                namespaces=namespaces,
                alias=body.alias,
                versions=body.versions,
                max_lanes=MAX_RESOLVE_LANES_PER_REF,
                max_rows=MAX_RESOLVE_ROWS_PER_LANE,
                can_read=can_read,
            )
        except Exception:
            logger.exception(
                "Ref resolve failed for one item; reporting it and continuing",
                extra={"ref_key": ref_key(ref), "tenant_id": ctx.tenant_id},
            )
            results.append(
                {
                    "ref": raw,
                    "refKey": ref_key(ref),
                    "decision": "error",
                    "error": {
                        "code": "INTERNAL_ERROR",
                        "reason": "resolve failed for this ref; the others are unaffected",
                    },
                }
            )
            continue
        item = {"ref": raw, "refKey": ref_key(ref), **resolution.as_dict()}
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# Per-item result builders
# ---------------------------------------------------------------------------

#: decision -> the wire error code a caller keys off.
_FAILURE_CODES = {
    "no_match": "REPRESENTATION_UNAVAILABLE",
    "archived": "ASSET_RESOLVE_ARCHIVED",
    "ambiguous": "ASSET_RESOLVE_AMBIGUOUS",
    "denied": "FORBIDDEN",
}


def _item_resolved(asset_id: str, result: dict) -> dict:
    return {
        "assetId": asset_id,
        "decision": "resolved",
        "representationId": result["representation_id"],
        "purpose": result["purpose"],
        "structure": result["structure"],
        "primaryComponentId": result["primary_component_id"],
        "componentCount": result["component_count"],
        "components": result["components"],
        "availability": "immediate",
        **({"playback": result["playback"]} if result.get("playback") else {}),
    }


def _item_failed(asset_id: str, result: dict) -> dict:
    decision = result.get("decision", "no_match")
    item = {
        "assetId": asset_id,
        "decision": decision,
        "availability": "unavailable",
        "error": {
            "code": _FAILURE_CODES.get(decision, "REPRESENTATION_UNAVAILABLE"),
            "reason": result.get("reason", decision),
        },
    }
    if result.get("representation_id"):
        item["representationId"] = result["representation_id"]
    if result.get("archived_component_ids"):
        item["error"]["archivedComponentIds"] = result["archived_component_ids"]
    if result.get("unavailable_component_ids"):
        item["error"]["unavailableComponentIds"] = result["unavailable_component_ids"]
    return item


def _item_errored(asset_id: str) -> dict:
    """An item the service could not evaluate at all.

    Distinct from every resolve decision on purpose. ``no_match`` / ``archived`` /
    ``denied`` are answers ABOUT the asset and each implies a different caller action;
    "we failed to look" implies retry, and must not be mistaken for any of them.
    """
    return {
        "assetId": asset_id,
        "decision": "error",
        "availability": "unavailable",
        "error": {
            "code": "INTERNAL_ERROR",
            "reason": "resolve failed for this asset; the others in this batch are unaffected",
        },
    }


def _resolve_item(item: BatchResolveItemRequest, body: BatchResolveRequest, ctx) -> dict:
    """Resolve one asset, converting ANY failure into that item's own decision.

    The exception boundary is per ITEM because that is what this endpoint promises:
    HTTP 207 with a decision for every asset. Without it, one asset whose stored tree
    is malformed — or whose per-item ``constraints`` fail validation — raised out of
    the list comprehension, the whole request became a 500, and every asset that DID
    resolve was discarded with it. A batch endpoint that loses 99 good answers to one
    bad row is worse than useless, because the caller cannot tell which asset was at
    fault or retry the rest.

    An unexpected exception is reported as its own decision rather than being folded
    into ``no_match``: "no representation matched" is a statement about the asset that
    the caller would act on by producing one, and that would be a lie here.
    """
    try:
        req = ResolveRequest(
            accepts=body.accepts,
            constraints=item.constraints,
            components=body.components,
            sign=body.sign,
        )
        result = resolve(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=item.asset_id,
            req=req,
            ctx=ctx,
        )
    except Exception:
        # Logged with the asset id so a 207 carrying an error item is still
        # diagnosable; the message is NOT put in the response, which would leak
        # internal detail to the caller.
        logger.exception(
            "Batch resolve failed for one item; reporting it and continuing",
            extra={"asset_id": item.asset_id, "tenant_id": ctx.tenant_id},
        )
        return _item_errored(item.asset_id)

    if result.get("decision") == "resolved":
        return _item_resolved(item.asset_id, result)
    return _item_failed(item.asset_id, result)


# ---------------------------------------------------------------------------
# Route handler
# ---------------------------------------------------------------------------


@app.post("/assets/resolve")
@tracer.capture_method
def resolve_batch():
    """Batch-resolve asset references; always returns HTTP 207."""
    ctx = get_current_context()
    raw_body = app.current_event.json_body or {}
    has_requests = "requests" in raw_body
    has_refs = "refs" in raw_body
    if has_requests == has_refs:
        raise BadRequestError("body must carry exactly one of 'requests' or 'refs'")

    if has_refs:
        body = parse_request_body(app, RefResolveRequest)
        results = _resolve_refs(body, ctx)
        # ``ref`` echoes the caller's own object and ``segmentMetadata`` rows carry
        # schema field names: both must round-trip verbatim through the camelCase
        # boundary (the same reason ``GET …/segments`` preserves ``payload``).
        data = {"results": results}
    else:
        body = parse_request_body(app, BatchResolveRequest)
        data = {"results": [_resolve_item(item, body, ctx) for item in body.requests]}

    response_body = json.dumps(
        {
            "data": data,
            "meta": {"requestId": ctx.correlation_id},
        },
        default=str,
    )
    return Response(
        status_code=207,
        content_type=content_types.APPLICATION_JSON,
        body=response_body,
    )
