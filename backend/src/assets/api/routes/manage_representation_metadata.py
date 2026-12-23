"""GET /assets/<asset_id>/representations/<rep_id>/metadata — one file's named values.

The raw tags of a file are read from ``…/embedded`` (paged, searchable). This read is the
other half: the NAMED fields the tag worker drew from them, grouped by namespace
(``technical.video``, ``embedded.exif``), with the block version each was checked against, and
the count of raw tags per standard. ``?versionId=`` selects a historical file version
(default: current).

Read-only by construction: no route writes ``named``. The answer exposes only what
``…/embedded`` already exposes about the same file, and an unknown asset, another tenant's
asset and an unknown file are the same 404 as on ``GET /assets/{id}/metadata``.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.global_metadata import read_representation_metadata
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.get("/assets/<asset_id>/representations/<rep_id>/metadata")
@tracer.capture_method
def get_representation_metadata(asset_id: str, rep_id: str):
    """One file's named namespaces and its raw-tag counts per standard."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    version_id = str(params.get("versionId") or "") or None
    read = read_representation_metadata(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        rep_id=rep_id,
        version_id=version_id,
    )
    if read is None:
        raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}")
    # ``value`` keys are block field names (camelCase): they must not be re-cased.
    return json_response(data=read, preserve_keys=frozenset({"value"}))
