"""Compiled-schema validator adapter — Entity parity.

Implements the ``MetadataValidator`` protocol (``entities.domain.metadata_service``) by
resolving each pinned block major's compiled artifact through the shared
``shared_utilities.schema_client`` (``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact``,
SigV4-signed with ``X-Source-Service: entity-service``, 8 s, cached: the body by content
hash, the status for 60 s) and delegating the decision to the domain-pure validator
(``entities.domain.schema_validator``).

**Fails closed**. A patched namespace the entity pins
whose artifact cannot be resolved — the Schema service is unreachable, refuses, answers
an unreadable body, or does not know the pinned major — refuses the write with
``SchemaUnavailableError`` (503 ``SCHEMA_UNAVAILABLE``). It used to be dropped from the
artifact set, so the domain validator saw no contract for it and the payload was written
unvalidated. The asset path keeps its own documented semantics.

The named accessors :meth:`CompiledSchemaValidator.resolve_entity_artifact` and
:meth:`CompiledSchemaValidator.resolve_relationship_artifact` still answer ``None`` on any
failure: their callers (the view semantic validator, edge metadata) treat ``None`` as
"unknown" and never as "no fields".

The capability block (``x-medialake-capabilities``) rides the same artifact, so the
editability check needs no extra Schema call.
"""

from __future__ import annotations

import logging
from typing import Any

from domain.schema_validator import CompiledArtifact, validate_patch

from shared_utilities.request_context import get_request_context
from shared_utilities.schema_client import BlockArtifact, SchemaClient, SchemaUnavailableError

logger = logging.getLogger(__name__)

#: The authorizer resolves this name to the entities service's ceiling (``schemas:read``).
SOURCE_SERVICE = "entity-service"


def _binding_major(binding: dict) -> int:
    """Read a pinned binding's MAJOR (default 1 — the resolver/publish default)."""
    major = binding.get("major")
    return int(major) if major is not None else 1


def _to_compiled(artifact: BlockArtifact) -> CompiledArtifact:
    return CompiledArtifact(
        schema_id=artifact.block_id,
        major=artifact.major,
        resolved_version=artifact.resolved_version,
        content_hash=artifact.content_hash,
        compiled_schema=artifact.compiled_schema,
        schema_status=artifact.schema_status,
    )


class CompiledSchemaValidator:
    """Resolves compiled artifacts and validates via the domain-pure core.

    Args:
        http_client: Optional client for the shared ``SchemaClient`` (a test seam); when
            omitted the client signs and sends through ``HttpClient`` on
            ``PLATFORM_API_BASE_URL``.
        schema_client: Optional pre-built ``SchemaClient`` (shares its caches).
    """

    def __init__(
        self,
        *,
        http_client: Any = None,
        schema_client: SchemaClient | None = None,
    ) -> None:
        self._schema = schema_client or SchemaClient(
            source_service=SOURCE_SERVICE, http_client=http_client
        )

    # -- Artifact resolution --------------------------------------------------

    def _required_artifact(self, tenant_id: str, schema_id: str, major: int) -> CompiledArtifact:
        """The artifact a pinned namespace validates against, or a 503 refusal.

        Raises:
            SchemaUnavailableError: the artifact could not be resolved, for any reason.
        """
        artifact = self._schema.block_artifact(tenant_id, schema_id, major)
        if artifact is None:
            raise SchemaUnavailableError(
                f"The pinned schema {schema_id}@{major} cannot be resolved, so this write "
                "cannot be validated and was refused. Retry; if it persists, re-pin the "
                "namespace to a published major."
            )
        return _to_compiled(artifact)

    def _resolve_artifact(
        self, tenant_id: str, schema_id: str, major: int
    ) -> CompiledArtifact | None:
        """One block major's artifact, or ``None`` when it cannot be resolved ("unknown").

        No sub-collection parameter: a block id is globally unique and carries its own plane,
        so entity and relationship blocks resolve through one identical call.
        """
        try:
            return self._required_artifact(tenant_id, schema_id, major)
        except SchemaUnavailableError:
            logger.warning(
                "Schema artifact unresolvable; treated as unknown",
                extra={"schema_id": schema_id, "major": major},
                exc_info=True,
            )
            return None

    def _artifacts_for(
        self, tenant_id: str, applied_schemas: list[dict], patch: dict
    ) -> dict[str, CompiledArtifact]:
        """Resolve compiled artifacts for every patched namespace that is pinned.

        Raises:
            SchemaUnavailableError: a pinned namespace's artifact cannot be resolved. The
                write is refused rather than written unvalidated.
        """
        by_namespace: dict[str, CompiledArtifact] = {}
        pinned = {
            b.get("schema_id"): _binding_major(b)
            for b in (applied_schemas or [])
            if isinstance(b, dict) and b.get("schema_id")
        }
        for namespace in patch:
            major = pinned.get(namespace)
            if major is None:
                continue  # not a pinned schema → unvalidated (domain handles)
            by_namespace[namespace] = self._required_artifact(tenant_id, namespace, major)
        return by_namespace

    # -- MetadataValidator protocol -------------------------------------------

    def validate(self, applied_schemas: list[dict], patch: dict):
        """Validate a schema-scoped patch.

        Returns ``(compliance_status, validation_errors)`` — the protocol shape
        the Entity write path consumes. A non-compliant result drives the route's
        422 ``ENTITY_VALIDATION_FAILED`` (nothing persists).
        """
        tenant_id = get_request_context().tenant_id
        artifacts = self._artifacts_for(tenant_id, applied_schemas, patch)
        # Namespaces already pinned on the entity are EXISTING assignments — a
        # user patch never assigns a schema for the first time (that pins the
        # binding); so the deprecated-schema rule warns rather than rejects.
        existing = {
            b.get("schema_id")
            for b in (applied_schemas or [])
            if isinstance(b, dict) and b.get("schema_id")
        }
        status, errors, _warnings = validate_patch(artifacts, patch, existing_namespaces=existing)
        return status, errors

    # -- Artifact accessor ----------------------------------------

    def resolve_relationship_artifact(
        self, tenant_id: str, schema_id: str, major: int = 1
    ) -> CompiledArtifact | None:
        """Resolve a RELATIONSHIP schema's compiled artifact (its edge metadata).

        Kept as a NAMED accessor even though it is now identical to
        :meth:`resolve_entity_artifact`, because the call sites read better for it and because
        the hazard it was built against is worth remembering: under V1 the resolver was
        sub-collection-scoped, a relationship schema lived under
        ``/v1/schemas/relationship-types/...``, and asking ``entity-types`` for it 404'd. That
        mistake failed SILENTLY — an unresolvable artifact is a legal "unknown" that skips the
        edge-field rule — so it was found by probing a deployed environment (rule
        028 never fired live) rather than by any test.

        **V2 removes the hazard rather than guarding it.** A block id is globally unique and
        carries its own plane, so there is no sub-collection to get wrong.
        """
        return self._resolve_artifact(tenant_id, schema_id, major)

    def resolve_entity_artifact(
        self, tenant_id: str, schema_id: str, major: int = 1
    ) -> CompiledArtifact | None:
        """Resolve one schema's compiled artifact by id (HTTP artifact read).

        Added for the View Definition semantic validator, which needs
        a TYPE's field set rather than a patch's per-namespace artifacts: it holds
        a schema id from the ``ENTITYTYPE#`` projection row's ``source_schema_id``
        and no ``applied_schemas`` list to look it up in.

        A public accessor rather than a second resolution path — reaching into
        ``_resolve_artifact`` from another module would fork the two-class cache model,
        and a validator that missed the memo would turn every draft save into a
        synchronous Schema call. ``None`` on any failure, which the caller must
        treat as "unknown", never as "no fields".
        """
        return self._resolve_artifact(tenant_id, schema_id, major)

    # -- Capability accessor --------------------------------------

    def capabilities_for(self, applied_schemas: list[dict], namespace: str) -> dict[str, dict]:
        """Per-field capability metadata for a pinned namespace.

        Exposes the ``x-medialake-capabilities`` block off the resolved artifact
        so the editability check needs no extra Schema call. Returns ``{}`` when
        the namespace is not pinned or unresolvable. This adapter provides the
        accessor only — it does NOT enforce editability/grants.
        """
        tenant_id = get_request_context().tenant_id
        pinned = {
            b.get("schema_id"): _binding_major(b)
            for b in (applied_schemas or [])
            if isinstance(b, dict) and b.get("schema_id")
        }
        major = pinned.get(namespace)
        if major is None:
            return {}
        artifact = self._resolve_artifact(tenant_id, namespace, major)
        return artifact.capabilities() if artifact is not None else {}


def build_default_validator() -> CompiledSchemaValidator:
    """Build the module-default compiled-schema validator for the Entity path.

    The shared client builds its HTTP client lazily from ``PLATFORM_API_BASE_URL``.
    """
    return CompiledSchemaValidator()
