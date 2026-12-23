"""Content-index mappings route: ``GET /v1/schemas/mappings``.

The indexes service owns the per-tenant content indexes and applies each published block's
mapping to them (7.4). The mapping itself is derived
HERE, by :func:`domain.mapping_generator.mapping_for_block_major`, because the derivation
needs the field records and their capability floors, which only Schema has, and because
the publish route derives the same mapping before it commits a major (SCHEMA-068). One
derivation, read by the reconciler over HTTP, means a published major and its index can
never be mapped two ways.

One item per visible block namespace whose scope and plane write a content document
(``asset``, ``segment``, ``entity``); collection, representation and relationship blocks
carry no indexed metadata and are omitted. Every non-draft major contributes, earliest
first, because a content index only grows: a path an archived major mapped is still in the
index under its old documents.
"""

from __future__ import annotations

import os

from app import app
from domain.content_mappings import DOCUMENT_KINDS, document_kind, mapping_item
from infra.constants import TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository
from paging import decode_offset, offset_page, page_size_param

from shared_utilities import get_current_context
from shared_utilities.api_helpers import paginated_response
from shared_utilities.exceptions import ValidationError

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


def _kinds_param() -> set[str]:
    raw = app.current_event.get_multi_value_query_string_values("kind") or []
    kinds = {value for item in raw for value in item.split(",") if value}
    unknown = sorted(kinds - set(DOCUMENT_KINDS))
    if unknown:
        raise ValidationError(
            f"Unknown kind {', '.join(unknown)}; expected one of {', '.join(DOCUMENT_KINDS)}."
        )
    return kinds or set(DOCUMENT_KINDS)


@app.get("/schemas/mappings")
def list_content_mappings():
    """Every visible block's content-index mapping. ``200`` / ``400``. Auth: ``schemas:read``.

    Paginated like every catalog list (default 50, at most 200). ``kind`` (repeatable or
    comma-separated) narrows to ``asset``, ``segment`` or ``entity``.
    """
    context = get_current_context()
    kinds = _kinds_param()
    page_size = page_size_param(
        app.current_event.get_query_string_value("pageSize"),
        default=_DEFAULT_PAGE_SIZE,
        maximum=_MAX_PAGE_SIZE,
    )
    candidates = sorted(
        (
            (block, kind)
            for block in _repository.list_blocks(context.tenant_id)
            if (kind := document_kind(block)) in kinds
        ),
        key=lambda pair: pair[0].namespace,
    )
    page, next_cursor, has_more = offset_page(
        candidates,
        offset=decode_offset(app.current_event.get_query_string_value("cursor")),
        page_size=page_size,
    )
    configs = _repository.list_block_configs(context.tenant_id)
    items = [
        item
        for block, kind in page
        if (
            item := mapping_item(
                block,
                kind,
                _repository.list_block_versions(context.tenant_id, block.block_id),
                configs.get(block.block_id),
            )
        )
        is not None
    ]
    return paginated_response(
        items,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        app=app,
        convert_case=False,
    )
