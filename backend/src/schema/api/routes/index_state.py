"""One block's content-index state: ``GET /v1/schemas/blocks/{blockId}/index-state``.

What the Schema service knows about how a block reaches the tenant's content index, from
schema-owned data only, for the block's settings screen:

* ``flaggedPaths``: every named field whose effective flags (its capability floor plus the
  block's ``indexing`` settings) put a typed path in the mapping, keyed ``namespace.name``,
  with the type and flags and the time the path was first published (``introducedAt``);
* ``revision``: the block's ``publish_seq``, the number the indexes reconcile compares to
  decide whether the tenant's index has caught up;
* ``budget``: the fields this partition's blocks map into the block's index family, against
  the limit a publish is refused past (``SCHEMA-067``), counted the way the publish check
  counts them.

The mapping is the one ``GET /schemas/mappings`` serves and the publish route charges
(:func:`domain.content_mappings.mapping_item`), so this screen and the index cannot disagree
about what the block maps. Whether the indexes service has APPLIED a path yet is that
service's own reconcile state in its own table, and this service reads no other service's
table, so it is not here.
"""

from __future__ import annotations

import os
from typing import Any

from app import app
from domain.content_mappings import document_kind, mapping_item
from domain.errors import SchemaNotFoundError
from domain.field_budget import check_budget
from domain.vocabulary import Origin
from infra.constants import TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository

from shared_utilities import get_current_context
from shared_utilities.api_helpers import json_response
from shared_utilities.content_mapping import FAMILY_BY_KIND

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))


def _flagged_paths(item: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if item is None:
        return {}
    return {
        path: {
            "fieldId": entry["field_id"],
            "type": entry["type"],
            "searchable": bool(entry.get("searchable")),
            "filterable": bool(entry.get("filterable")),
            "sortable": bool(entry.get("sortable")),
        }
        for path, entry in sorted(item["flaggedPaths"].items())
    }


@app.get("/schemas/blocks/<block_id>/index-state")
def get_block_index_state(block_id: str):
    """One block's flagged index paths and its partition's field budget. ``200`` / ``404``.

    Auth: ``schemas:read``. A block whose fields are written on no content document
    (relationship and collection blocks) answers with no family, no paths and no budget.
    """
    context = get_current_context()
    block = _repository.get_block(context.tenant_id, block_id)
    if block is None:
        raise SchemaNotFoundError(f"No block {block_id!r} in this tenant.")

    kind = document_kind(block)
    family = FAMILY_BY_KIND.get(kind or "")
    configs = _repository.list_block_configs(context.tenant_id)
    own = (
        mapping_item(
            block,
            kind,
            _repository.list_block_versions(context.tenant_id, block_id),
            configs.get(block_id),
        )
        if kind is not None
        else None
    )

    budget = None
    if family is not None and kind is not None:
        # The partition the block is charged to: the seeded catalog's reserve for a system
        # block, the tenant's own budget for a tenant block (`_assert_field_budget`).
        system = block.origin is Origin.SYSTEM
        existing = []
        for other in _repository.list_blocks(context.tenant_id):
            other_kind = document_kind(other)
            if other.block_id == block_id or other.origin is not block.origin or not other_kind:
                continue
            item = mapping_item(
                other,
                other_kind,
                _repository.list_block_versions(context.tenant_id, other.block_id),
                configs.get(other.block_id),
            )
            if item is not None:
                existing.append((item["namespace"], other_kind, item["mapping"]))
        check = check_budget(
            namespace=block.namespace,
            kind=kind,
            mapping=own["mapping"] if own else {},
            existing=existing,
            system=system,
        )
        budget = {"family": str(family), "used": check.used, "limit": check.budget}

    return json_response(
        {
            "blockId": block.block_id,
            "namespace": block.namespace,
            "kind": kind,
            "family": str(family) if family is not None else None,
            "revision": block.publish_seq,
            "flaggedPaths": _flagged_paths(own),
            "introducedAt": dict(sorted((own or {}).get("introducedAt", {}).items())),
            "budget": budget,
        },
        convert_case=False,
        app=app,
    )


__all__ = ["get_block_index_state"]
