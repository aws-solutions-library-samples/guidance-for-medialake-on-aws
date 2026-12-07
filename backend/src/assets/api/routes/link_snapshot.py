"""``GET /assets/<asset_id>/link-snapshot`` — the asset as an entity relationship shows it.

Called by the entities read plane (signed, ``assets:read``) when it projects an
asset-sourced relationship and when an asset event says the asset changed. Built from the
asset's own records rather than its search document, so a link created before the asset is
indexed still shows the asset. ``?fields=`` names the tenant's predicate fields.
"""

from __future__ import annotations

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.link_snapshot import build_link_snapshot, parse_fields
from handler import app, tracer
from infra.repositories import AssetRepository
from infra.tree import assemble_tree

from shared_utilities import get_current_context, json_response

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.get("/assets/<asset_id>/link-snapshot")
@tracer.capture_method
def get_link_snapshot(asset_id: str):
    """Return ``{display, predicates}`` for one asset; 404 when the asset does not exist."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    try:
        fields = parse_fields(params.get("fields"))
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    rows = _repository.get_asset_tree(ctx.tenant_id, asset_id)
    if not rows:
        raise NotFoundError(f"Asset {asset_id} not found")
    # Keys are left as built: ``predicates`` is keyed by the caller's own field names,
    # which case conversion would rewrite.
    return json_response(
        build_link_snapshot(assemble_tree(rows), rows, fields), app=app, convert_case=False
    )
