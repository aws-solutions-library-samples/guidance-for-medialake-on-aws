"""Embedded metadata reads — the two-level shape.

GET /assets/<asset_id>/embedded
    The Embedded TAB in one call: every representation at its CURRENT version
    — file identity + standards groups with counts + ★ key fields. The client
    never fans out per rep or per version. Blocks are read server-side only
    for standards whose pin-set is non-empty (a Lens-scale block is never
    loaded to serve zero pins).

GET /assets/<asset_id>/representations/<rep_id>/embedded
    The browser-modal REGISTRY for one rep: paged, grouped by standard,
    server-side searchable (?q= over path/value), ?version= defaulting to
    current — historical versions fetched lazily on selection, never
    preloaded.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.embedded_pinsets import resolve_pin_set
from domain.embedded_service import build_rep_summary, search_registry
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import decode_cursor, encode_cursor, get_current_context, json_response
from shared_utilities.pagination import parse_page_size

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

_MAX_PAGE_SIZE = 500
_DEFAULT_PAGE_SIZE = 100


@app.get("/assets/<asset_id>/embedded")
@tracer.capture_method
def get_asset_embedded(asset_id: str):
    """Embedded summaries for every representation at its current version."""
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    # ★ pin-sets: tenant override wins wholesale per standard, else platform
    # defaults — loaded ONCE per call.
    overrides = _repository.get_embedded_pinset_overrides(ctx.tenant_id)

    def _pins(standard: str):
        return resolve_pin_set(standard, overrides)

    reps = _repository.list_representations(ctx.tenant_id, asset_id)
    reps.sort(
        key=lambda r: (
            str((r.get("purposes") or [""])[0]),
            str(r.get("representation_id") or ""),
        )
    )

    summaries: list[dict] = []
    for rep in reps:
        rep_id = str(rep.get("representation_id") or "")
        version = str(rep.get("current_version_id") or "")
        metas = _repository.list_embedded_block_metas(ctx.tenant_id, asset_id, rep_id, version)

        def _loader(standard: str, _rep_id=rep_id, _version=version):
            return _repository.get_embedded_block(
                ctx.tenant_id, asset_id, _rep_id, _version, standard
            )

        summaries.append(build_rep_summary(rep, metas, _loader, _pins))

    return json_response(
        data={"asset_id": asset_id, "representations": summaries},
        preserve_keys=frozenset({"key_fields"}),
    )


@app.get("/assets/<asset_id>/representations/<rep_id>/embedded")
@tracer.capture_method
def get_representation_embedded(asset_id: str, rep_id: str):
    """The full registry for one representation — paged, searchable, versioned."""
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    rep = _repository.get_representation(ctx.tenant_id, asset_id, rep_id)
    if rep is None:
        raise NotFoundError(f"Representation {rep_id} not found on asset {asset_id}")

    params = app.current_event.query_string_parameters or {}
    # ``?versionId=`` selects a historical representation version; default current.
    version = str(params.get("versionId") or rep.get("current_version_id") or "")

    q = params.get("q")
    limit = parse_page_size(
        params, "limit", "pageSize", default=_DEFAULT_PAGE_SIZE, maximum=_MAX_PAGE_SIZE
    )
    cursor_param = params.get("cursor")
    offset = int((decode_cursor(cursor_param) or {}).get("o", 0)) if cursor_param else 0

    metas = _repository.list_embedded_block_metas(ctx.tenant_id, asset_id, rep_id, version)
    blocks = []
    for meta in metas:
        block = _repository.get_embedded_block(
            ctx.tenant_id, asset_id, rep_id, version, str(meta.get("standard") or "")
        )
        if block is not None:  # belt-and-braces: commit-marker means meta implies parts
            blocks.append(block)

    result = search_registry(blocks, q=q, offset=offset, limit=limit)
    next_offset = result["next_offset"]

    return json_response(
        data={
            "asset_id": asset_id,
            "rep_id": rep_id,
            "versionId": version,
            "total_fields": result["total"],
            "groups": result["groups"],
            "items": result["items"],
            "pagination": {
                "next_cursor": encode_cursor({"o": next_offset})
                if next_offset is not None
                else None,
                "has_more": next_offset is not None,
                "page_size": limit,
            },
        }
    )
