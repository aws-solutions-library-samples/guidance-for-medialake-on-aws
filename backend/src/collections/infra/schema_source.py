"""Schema's compiled artifact for a collection block (the Schema client port).

Implements :class:`domain.ports.BlockSchemaSource` over :class:`shared_utilities.schema_client.SchemaClient`:
SigV4-signed calls to the Schema service as ``collections-service`` (registry ceiling
``schemas:read``). The client holds the answers for 60 seconds, so a hot collection costs no
repeat call.

A collection type binds a block by namespace. The newest live major is read from the
namespace's config (``resolvableMajor``: the highest ``active`` major, else the highest
``deprecated`` one), then its artifact from
``GET /schemas/blocks/{blockId}/versions/{major}/artifact``.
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
    """Resolves a namespace to the compiled schema of its newest live major."""

    def __init__(self, client: SchemaClient | None = None) -> None:
        self._client = client or SchemaClient(source_service=SOURCE_SERVICE)

    def block_schema(self, tenant_id: str, namespace: str) -> BlockSchema:
        config = self._client.namespace_config(tenant_id, namespace)
        if config is None or not config.get("blockId"):
            raise _invalid(f"No schema block claims the namespace {namespace!r}")
        if str(config.get("scope") or "") != COLLECTION_SCOPE:
            raise _invalid(
                f"Block {namespace!r} is not a collection block (scope {config.get('scope')!r})"
            )
        major = config.get("resolvableMajor")
        if not isinstance(major, int) or isinstance(major, bool) or major < 1:
            raise _invalid(f"Block {namespace!r} has no live major")
        artifact = self._client.block_artifact(tenant_id, str(config["blockId"]), major)
        if artifact is None:
            raise _invalid(f"Block {namespace!r} has no published major {major}")
        return BlockSchema(
            namespace=namespace,
            major=int(major),
            content_hash=artifact.content_hash,
            schema=artifact.compiled_schema,
            version=artifact.resolved_version,
        )
