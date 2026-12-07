"""Print a shipped block body's described fields as JSON (schema domain, own process).

Run by ``test_shipped_bound_prompts_expand.py`` in a subprocess: the schema and prompts
domains both import a top-level ``domain`` package, so they cannot share one interpreter.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_backend = Path(__file__).resolve().parents[2]
for path in (
    _backend.parent / "layers" / "shared-utilities" / "python",
    _backend / "src",
    _backend / "src" / "schema",
    _backend,
):
    sys.path.insert(0, str(path))

from domain.block_compiler import describe_block_fields, resolve_block_major  # noqa: E402
from domain.catalog import CANONICAL_FIELDS  # noqa: E402
from domain.records import Block, BlockFieldReference, BlockVersion  # noqa: E402
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus  # noqa: E402

from tests.schema._catalog_records import _to_field  # noqa: E402

body = json.loads(Path(sys.argv[1]).read_text())
catalog = {f.field_id: _to_field(f) for f in CANONICAL_FIELDS}
block = Block(
    block_id="blk-shipped",
    namespace=body["namespace"],
    scope=Scope(body["scope"]),
    plane=Plane(body["plane"]),
    origin=Origin.SYSTEM,
    status=BlockStatus.ACTIVE,
    latest_major=1,
)
refs = [
    BlockFieldReference(
        field_id=f["fieldId"],
        name=f["name"],
        required=bool(f.get("required")),
        tightenings=f.get("tightenings") or {},
    )
    for f in body["fields"]
]
version = BlockVersion(
    block_id="blk-shipped",
    major=1,
    status=VersionStatus.ACTIVE,
    fields=refs,
    field_snapshot=[catalog[r.field_id] for r in refs],
    content_hash="h",
)
print(json.dumps(describe_block_fields(resolve_block_major(block, version))))
