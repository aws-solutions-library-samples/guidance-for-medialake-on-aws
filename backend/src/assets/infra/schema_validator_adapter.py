"""Compiled-schema validator adapter — the real MetadataValidator.

Implements the ``MetadataValidator`` protocol (``assets.domain.metadata_service``) by
resolving each namespace's compiled artifact, at the major the namespace config named
(``schema_bindings``, from ``resolvableMajor``), through the shared
``shared_utilities.schema_client`` (``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact``,
SigV4-signed, 8 s, cached: the body by content hash, the status for 60 s) and delegating the
decision to the domain-pure validator (``assets.domain.schema_validator``).

The transport, signing, timeout and caches are the shared client's; this module only maps its
answers onto the write path's semantics. Nothing pins a major to an asset: the binding comes from
the namespace config the write already resolved. A binding whose artifact cannot be read fails
closed (:class:`SchemaUnavailableError`, 503) on the asset-whole path, so a write never lands
unchecked; :meth:`CompiledSchemaValidator.artifact_for_bindings` returns ``None`` so the segment
plane can strict-fail a bound namespace.

The domain validator applies the SCHEMA-017 status semantics carried on the artifact, so a
deprecated major keeps validating with a warning. The capability block
(``x-medialake-capabilities``) and ``resolved_version`` ride the artifact the validator returns,
so the editability check and the version stamp need no extra Schema call.

Tenant scoping: the ``MetadataValidator.validate`` protocol receives no tenant argument, so
the adapter reads it from the ambient request context at call time.
"""

from __future__ import annotations

import logging
from typing import Any

from domain.models import ComplianceStatus
from domain.schema_validator import CompiledArtifact, validate_patch

from shared_utilities.request_context import get_request_context
from shared_utilities.schema_client import BlockArtifact, SchemaClient, SchemaUnavailableError

logger = logging.getLogger(__name__)

#: The authorizer resolves this name to the assets service's ceiling (``schemas:read``).
SOURCE_SERVICE = "asset-service"


def _binding_major(binding: dict) -> int:
    """A binding's MAJOR (default 1 - the resolver's default)."""
    major = binding.get("major")
    return int(major) if major is not None else 1


def _payload_field_name(key: str, caps: dict) -> str:
    """The PAYLOAD property a capability entry describes.

    Schema-v2 block artifacts key ``x-medialake-capabilities`` by ``blockId:fieldId``
    (see ``schema.domain.block_compiler``) and carry the property name in ``name``;
    legacy artifacts key the block by the property name itself. Returning the key
    for a block artifact handed callers ``blk-…:fld-…`` as a "field name" — the
    marker editor rendered it as a label, found no value under it, and saved an
    edit under that key instead of the real property.
    """
    name = caps.get("name")
    return name if isinstance(name, str) and name else key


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
        # Authoring descriptors returned alongside the compiled artifact, under the
        # artifact's immutable key.
        self._field_memo: dict[tuple[str, int, str, str], list[dict[str, Any]]] = {}

    # -- Artifact resolution --------------------------------------------------

    def _to_compiled(self, artifact: BlockArtifact) -> CompiledArtifact:
        compiled = CompiledArtifact(
            schema_id=artifact.block_id,
            major=artifact.major,
            resolved_version=artifact.resolved_version,
            content_hash=artifact.content_hash,
            compiled_schema=artifact.compiled_schema,
            schema_status=artifact.schema_status,
        )
        if artifact.fields:
            self._field_memo[
                (
                    artifact.block_id,
                    artifact.major,
                    artifact.resolved_version,
                    artifact.content_hash,
                )
            ] = [dict(f) for f in artifact.fields]
        return compiled

    def _resolve_artifact(
        self, tenant_id: str, schema_id: str, major: int
    ) -> CompiledArtifact | None:
        """One pinned block major's artifact, or ``None`` when it cannot be resolved.

        ``None`` covers both an authoritative 404 and an unavailable Schema service; on this
        path both leave the namespace unvalidated, as they always have.
        """
        try:
            artifact = self._schema.block_artifact(tenant_id, schema_id, major)
        except SchemaUnavailableError:
            logger.warning(
                "Schema artifact unavailable; schema treated as unvalidated",
                extra={"block_id": schema_id, "major": major},
                exc_info=True,
            )
            return None
        return self._to_compiled(artifact) if artifact is not None else None

    def _artifacts_for(
        self,
        tenant_id: str,
        bindings_by_namespace: dict[str, list[dict]],
        values: dict,
    ) -> dict[str, CompiledArtifact]:
        """Resolve the compiled artifact of every written namespace that has a binding.

        A namespace with no binding (the config resolved no major) is left out, so it is
        unvalidated. A binding whose artifact cannot be read is a failure, not a pass.

        Raises:
            SchemaUnavailableError: a bound artifact is missing or the Schema service is down.
        """
        by_namespace: dict[str, CompiledArtifact] = {}
        for namespace in values:
            for binding in bindings_by_namespace.get(namespace) or []:
                if not isinstance(binding, dict):
                    continue
                schema_id = binding.get("schemaId") or binding.get("schema_id")
                if not schema_id:
                    continue
                major = _binding_major(binding)
                artifact = self._schema.block_artifact(tenant_id, schema_id, major)
                if artifact is None:
                    raise SchemaUnavailableError(
                        f"The compiled schema of '{namespace}' ({schema_id}@{major}) was not found"
                    )
                by_namespace[namespace] = self._to_compiled(artifact)
                break
        return by_namespace

    # -- MetadataValidator protocol -------------------------------------------

    def validate(
        self,
        bindings_by_namespace: dict[str, list[dict]],
        values: dict,
        *,
        sent_keys: dict[str, frozenset[str]] | None = None,
    ) -> tuple[ComplianceStatus, list[dict], dict[str, CompiledArtifact]]:
        """Validate the values a write will store, one per namespace.

        ``bindings_by_namespace[ns]`` is the namespace config's ``schema_bindings``.
        ``values`` holds the value after the write is merged into the stored one, so a required
        field the write does not name does not fail it; ``sent_keys`` names, for a namespace that
        already holds a value, the keys the write sent (see
        :func:`domain.schema_validator.validate_patch`).

        Returns ``(compliance_status, validation_errors, artifacts)``. A non-compliant result
        drives the route's 422 ``ASSET_VALIDATION_FAILED`` (nothing persists); ``artifacts`` are
        the compiled artifacts checked, for the capability block and ``resolved_version``.
        """
        tenant_id = get_request_context().tenant_id
        artifacts = self._artifacts_for(tenant_id, bindings_by_namespace, values)
        status, errors, _warnings = validate_patch(artifacts, values, sent_keys=sent_keys)
        return status, errors, artifacts

    # -- Binding-based validation ----------------------------------------------
    #
    # The segment plane validates against the NAMESPACE RECORD's own
    # schemaBindings — there is no per-row pin to consult (a segment row IS one
    # namespace's payload). The artifact is resolved ONCE per request and every
    # item validates against it.

    def artifact_for_bindings(self, bindings: list[dict]) -> CompiledArtifact | None:
        """Resolve the compiled artifact for a namespace's binding set.

        Bindings arrive in the config wire shape (``{schemaId, major}``; snake
        accepted). The first resolvable binding wins — seeded segment
        namespaces bind exactly one schema. Returns ``None`` when no binding
        resolves; the caller decides whether that is strict-fail (bindings
        exist but are unresolvable — never write unvalidated silently) or
        unvalidated (no bindings at all).
        """
        tenant_id = get_request_context().tenant_id
        for binding in bindings or []:
            if not isinstance(binding, dict):
                continue
            schema_id = binding.get("schemaId") or binding.get("schema_id")
            if not schema_id:
                continue
            artifact = self._resolve_artifact(tenant_id, schema_id, _binding_major(binding))
            if artifact is not None:
                return artifact
        return None

    @staticmethod
    def reference_fields_of(artifact: CompiledArtifact) -> list[str]:
        """Field names typed ``reference`` on the artifact.

        Read from the compiled ``x-medialake-capabilities`` block's
        ``fieldType`` facts — the same no-second-call channel as editability.
        Artifacts compiled before the fact existed simply report no
        reference fields, which skips the semantic checks rather than
        misfiring them.
        """
        capabilities = (artifact.compiled_schema or {}).get("x-medialake-capabilities") or {}
        return [
            _payload_field_name(key, caps)
            for key, caps in capabilities.items()
            if isinstance(caps, dict) and caps.get("fieldType") == "reference"
        ]

    @staticmethod
    def editable_fields_of(artifact: CompiledArtifact) -> list[str]:
        """Field names the schema marks ``editable`` on the artifact.

        Read from the compiled ``x-medialake-capabilities`` block, the same
        no-second-call channel :meth:`reference_fields_of` uses. An
        artifact compiled before the fact existed reports no editable fields,
        which withholds the affordance rather than offering one the write path
        would reject — the safe direction for a missing fact.

        ``systemDefined`` is deliberately NOT consulted. The compiler already
        forces ``editable=False`` for a system-defined field, so re-checking it
        here would encode the same rule twice and let the two drift. Reading the
        single flag the compiler emits keeps the schema authoritative.
        """
        capabilities = (artifact.compiled_schema or {}).get("x-medialake-capabilities") or {}
        return sorted(
            _payload_field_name(key, caps)
            for key, caps in capabilities.items()
            if isinstance(caps, dict) and caps.get("editable") is True
        )

    def editable_field_descriptors_of(self, artifact: CompiledArtifact) -> list[dict[str, Any]]:
        """Reasoned authoring descriptors for schema-editable fields.

        Rich field descriptions arrive beside the compiled artifact and are
        cached under the same immutable key. Legacy artifacts fall back to their
        property schema and capability facts. Unsupported control types remain in
        the result as read-only descriptors so callers can explain why no editor
        is available without hiding the field.
        """
        compiled = artifact.compiled_schema or {}
        capabilities = compiled.get("x-medialake-capabilities") or {}
        key = (
            artifact.schema_id,
            artifact.major,
            artifact.resolved_version,
            artifact.content_hash,
        )
        declared = {
            field.get("name"): field
            for field in self._field_memo.get(key, [])
            if isinstance(field.get("name"), str)
        }
        properties = compiled.get("properties") or {}
        required = set(compiled.get("required") or [])
        supported_types = {"string", "text", "number", "integer", "enum", "boolean"}
        descriptors: list[dict[str, Any]] = []
        for capability_key, caps in capabilities.items():
            if not isinstance(caps, dict) or caps.get("editable") is not True:
                continue
            name = _payload_field_name(capability_key, caps)
            source = declared.get(name) or {}
            prop = properties.get(name) if isinstance(properties.get(name), dict) else {}
            raw_field_type = source.get("type") or caps.get("fieldType") or prop.get("type")
            if isinstance(raw_field_type, list):
                non_null_types = [value for value in raw_field_type if value != "null"]
                field_type = (
                    non_null_types[0]
                    if len(non_null_types) == 1 and isinstance(non_null_types[0], str)
                    else None
                )
            else:
                field_type = raw_field_type
            if source.get("enum") is not None or prop.get("enum") is not None:
                field_type = "enum"
            constraints = source.get("constraints")
            if not isinstance(constraints, dict):
                constraints = {
                    constraint: value
                    for constraint, value in prop.items()
                    if constraint not in {"type", "title", "description"}
                }
            supported = isinstance(field_type, str) and field_type in supported_types
            descriptor = {
                "name": name,
                "displayName": source.get("displayName") or caps.get("displayName") or name,
                "type": field_type or "unknown",
                "required": bool(source.get("required", name in required)),
                "multiline": field_type == "text",
                "constraints": dict(constraints),
                "supported": supported,
                "readOnly": not supported,
            }
            enum_values = source.get("enum")
            if enum_values is None:
                enum_values = prop.get("enum")
            if isinstance(enum_values, list):
                descriptor["enum"] = list(enum_values)
            descriptors.append(descriptor)
        return sorted(descriptors, key=lambda field: field["name"])

    def validate_payload_against_artifact(
        self, artifact: CompiledArtifact, namespace: str, payload: dict
    ) -> list[dict]:
        """Validate ONE payload against a pre-resolved artifact.

        Returns the error list (empty when compliant) so the batch path can
        name every failing item. The namespace is treated as an
        namespace's bound major, so a deprecated schema warns rather than rejects, as on the
        asset-whole path.
        """
        status, errors, _warnings = validate_patch({namespace: artifact}, {namespace: payload})
        if status == ComplianceStatus.NON_COMPLIANT:
            return errors
        return []


def build_default_validator() -> CompiledSchemaValidator:
    """Build the module-default compiled-schema validator for the Asset path.

    The shared client builds its HTTP client lazily from ``PLATFORM_API_BASE_URL``.
    """
    return CompiledSchemaValidator()
