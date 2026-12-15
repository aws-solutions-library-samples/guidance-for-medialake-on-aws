"""Schema's compiled artifact for a collection block (the Schema client port).

Implements :class:`domain.ports.BlockSchemaSource` over :class:`shared_utilities.schema_client.SchemaClient`:
SigV4-signed calls to the Schema service as ``collections-service`` (registry ceiling
``schemas:read``). The client holds the answers for 60 seconds, so a hot collection costs no
repeat call.

Deviation from the design's wording: the design names ``POST /schemas/compositions/resolve``, but
that route takes a *profile* set (``profileIds``), not a block, and the profile model that would
let a type bind one is deferred (design, Types: Later). A collection type binds a block, so the
two read routes the Assets and Entities validators already use answer the question exactly:
``GET /schemas/blocks/by-namespace/{namespace}`` (the block and its scope) and
``GET /schemas/blocks/{blockId}/versions/{major}/artifact`` (the compiled schema and its content
hash). When the profile model lands, only this adapter changes.
"""

from __future__ import annotations

from domain.errors import CollectionValidationError
from domain.ports import BlockSchema

from shared_utilities.schema_client import SchemaClient

#: Must match the registry key in ``infra/stacks/api_stack.py::_seed_service_registry``.
SOURCE_SERVICE = "collections-service"
COLLECTION_SCOPE = "collection"


def _invalid(message: str) -> CollectionValidationError:
    return CollectionValidationError(message, error_code="TYPE_BLOCK_INVALID", field="block")


class SchemaBlockSource:
    """Resolves ``(namespace, major)`` to the compiled schema of a collection-scoped block."""

    def __init__(self, client: SchemaClient | None = None) -> None:
        self._client = client or SchemaClient(source_service=SOURCE_SERVICE)

    def block_schema(self, tenant_id: str, namespace: str, major: int) -> BlockSchema:
        block = self._client.block_by_namespace(tenant_id, namespace)
        if block is None or not block.get("blockId"):
            raise _invalid(f"No schema block claims the namespace {namespace!r}")
        if str(block.get("scope") or "") != COLLECTION_SCOPE:
            raise _invalid(
                f"Block {namespace!r} is not a collection block (scope {block.get('scope')!r})"
            )
        artifact = self._client.block_artifact(tenant_id, str(block["blockId"]), int(major))
        if artifact is None:
            raise _invalid(f"Block {namespace!r} has no published major {major}")
        return BlockSchema(
            namespace=namespace,
            major=int(major),
            content_hash=artifact.content_hash,
            schema=artifact.compiled_schema,
        )
