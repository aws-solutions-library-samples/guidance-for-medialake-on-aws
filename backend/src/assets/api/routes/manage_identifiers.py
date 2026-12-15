"""Asset identifiers.

GET  /assets/<asset_id>/identifiers        — every identifier the asset carries, by scope
PUT  /assets/<asset_id>/identifiers        — replace the values of each scope named
POST /assets/identifiers/lookup            — which live assets carry these values of a scope

Registration gives every original its ``filename`` and ``clip-name``; this is how a producer
adds the rest (a reel, a tape, a UMID, an OMC identifier) and how one finds an asset by what
another system calls it.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.asset_identifiers import (
    LookupIdentifiersRequest,
    PutIdentifiersRequest,
    normalise,
)
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _by_scope(rows: list[dict]) -> dict[str, list[str]]:
    identifiers: dict[str, list[str]] = {}
    for row in sorted(rows, key=lambda r: (str(r.get("scope")), str(r.get("normalised_value")))):
        identifiers.setdefault(str(row.get("scope")), []).append(str(row.get("value")))
    return identifiers


def _require_asset(tenant_id: str, asset_id: str) -> None:
    core = _repository.find_meta_core(tenant_id, asset_id)
    if core is None or core.get("is_deleted"):
        raise NotFoundError(f"Asset '{asset_id}' not found")


@app.post("/assets/identifiers/lookup")
@tracer.capture_method
def lookup_identifiers():
    """Answer, for each value, the live assets that carry it in the scope (exact,
    normalised). A trashed asset is left out: it is not there to be linked to."""
    ctx = get_current_context()
    body = parse_request_body(app, LookupIdentifiersRequest)
    # Every value is answered under its own spelling as the service received it —
    # request strings are stripped (BaseRequest), so " A001 " comes back as "A001" — and
    # the table is read once per normalised value.
    asked = list(dict.fromkeys(body.values))
    normalised_of = {value: normalise(value) for value in asked}
    pointers = _repository.lookup_identifiers(
        ctx.tenant_id, body.scope, list(dict.fromkeys(normalised_of.values()))
    )
    candidates = {str(row.get("asset_id")) for rows in pointers.values() for row in rows}
    cores = _repository.find_meta_cores(ctx.tenant_id, sorted(candidates))
    live = {asset_id for asset_id, core in cores.items() if not core.get("is_deleted")}
    return json_response(
        data={
            "scope": body.scope,
            "results": [
                {
                    "value": value,
                    "assetIds": sorted(
                        {str(row.get("asset_id")) for row in pointers.get(normalised_of[value], [])}
                        & live
                    ),
                }
                for value in asked
            ],
        }
    )


@app.get("/assets/<asset_id>/identifiers")
@tracer.capture_method
def get_asset_identifiers(asset_id: str):
    """Every identifier the asset carries, values as written, grouped by scope."""
    ctx = get_current_context()
    _require_asset(ctx.tenant_id, asset_id)
    rows = _repository.list_asset_identifiers(ctx.tenant_id, asset_id)
    return json_response(data={"assetId": asset_id, "identifiers": _by_scope(rows)})


@app.put("/assets/<asset_id>/identifiers")
@tracer.capture_method
def put_asset_identifiers(asset_id: str):
    """Replace the values of each scope the body names; scopes it does not name stay."""
    ctx = get_current_context()
    body = parse_request_body(app, PutIdentifiersRequest)
    _require_asset(ctx.tenant_id, asset_id)
    try:
        _repository.replace_asset_identifiers(ctx.tenant_id, asset_id, body.identifiers)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    rows = _repository.list_asset_identifiers(ctx.tenant_id, asset_id)
    return json_response(data={"assetId": asset_id, "identifiers": _by_scope(rows)})
