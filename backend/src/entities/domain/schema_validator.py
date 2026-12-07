"""Domain-pure compiled-schema validation core — Entity parity.

Mirror of ``assets.domain.schema_validator``: the validation *decision* logic,
with no AWS and no I/O. Given a compiled JSON Schema artifact (the immutable
class — resolved fields + the ``x-medialake-capabilities`` block) and a payload,
it:

* validates the payload against the compiled schema (jsonschema Draft 2020-12)
  and produces **field-level** errors ``[{field, rule, message}]``;
* enforces **schema-status semantics** (consumer-side):
  an **archived** schema rejects every write; a **deprecated** schema rejects a
  **new** assignment but lets an **existing** assignment keep writing with a
  warning;
* exposes the per-field **capability metadata** (``editable`` et al.) off the
  same artifact so the editability check needs no extra Schema call
   — this module provides the accessor only, it does NOT enforce
  editability/grants.

The validator is **form-agnostic**: it validates a single namespace's value
against a single compiled artifact. The user-patch path (schema-scoped body) and
the system-envelope path (one namespace value) both compose it.

The infra adapter (``entities/infra/schema_validator_adapter.py``) resolves the
artifacts (HTTP artifact read from the Schema Service)
and feeds them here; this module never learns where they came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from domain.metadata_models import ComplianceStatus
from jsonschema import Draft202012Validator

__all__ = [
    "SchemaStatus",
    "CompiledArtifact",
    "NamespaceValidation",
    "CAPABILITIES_KEY",
    "capabilities_by_name",
    "capabilities_of",
    "field_capability",
    "validate_value",
    "validate_patch",
]

#: The capability block key embedded in every compiled artifact by the compiler
#: (``x-`` prefixed so a strict Draft 2020-12 validator ignores it).
CAPABILITIES_KEY = "x-medialake-capabilities"


class SchemaStatus:
    """Schema lifecycle status tokens (mirrors the Schema domain's vocabulary)."""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class CompiledArtifact:
    """An immutable compiled-schema artifact for one ``(schemaId, major)``.

    Carries everything the validator needs without a Schema call: the compiled
    Draft 2020-12 document (incl. the capability block), the resolved-version +
    content-hash cache key, and the schema's lifecycle status.
    """

    schema_id: str
    major: int
    resolved_version: str
    content_hash: str
    compiled_schema: dict[str, Any]
    schema_status: str = SchemaStatus.ACTIVE

    def capabilities(self) -> dict[str, dict]:
        """Per-field capability metadata."""
        return capabilities_of(self.compiled_schema)


@dataclass
class NamespaceValidation:
    """Per-namespace validation outcome."""

    namespace: str
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def capabilities_of(compiled_schema: dict[str, Any]) -> dict[str, dict]:
    """Return the ``x-medialake-capabilities`` block, or ``{}`` when absent."""
    caps = compiled_schema.get(CAPABILITIES_KEY)
    return caps if isinstance(caps, dict) else {}


def capabilities_by_name(raw: object) -> dict[str, dict]:
    """Index a capabilities map by field NAME, whichever shape it arrived in.

    V1 keys by name; V2 keys by ``"{blockId}:{fieldId}"``. Both carry ``name`` inside the entry,
    so indexing on the value rather than the key reads both without a version flag — and there is
    no version flag to read, because the V2 schema design keeps nothing backwards compatible.
    The payload is keyed by name either way (the compiled ``properties`` are names), so this is
    the view to use whenever a capability is looked up for a payload field.

    A name appearing twice keeps the FIRST entry. Under V2 that should not happen — capabilities
    are keyed ``(blockId, fieldId)`` and a wire name is unique within a major (``SCHEMA-045``) —
    but two blocks mounted at different paths can legitimately declare the same leaf name, and
    callers address fields by bare name. Taking the first is stable given the compiler's
    sorted emission; taking the last would make the answer depend on mount order.

    Falls back to the KEY when an entry carries no ``name``, so a hand-built or older map still
    resolves rather than silently contributing nothing.
    """
    if not isinstance(raw, dict):
        return {}
    indexed: dict[str, dict] = {}
    for key, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        resolved = name if isinstance(name, str) and name else key
        if isinstance(resolved, str) and resolved and resolved not in indexed:
            indexed[resolved] = entry
    return indexed


def field_capability(compiled_schema: dict[str, Any], field_name: str) -> dict[str, Any]:
    """Return one field's capability facts (editable/sortable/…), or ``{}``.

    Accessor for the editability enforcement — this module
    surfaces the facts but never enforces them.
    """
    return capabilities_of(compiled_schema).get(field_name, {})


def _error_field_path(error: Any) -> str:
    """Render a jsonschema error's location as a dotted field path.

    Root-level failures (e.g. a missing required field named in the message)
    resolve to the offending property name where jsonschema exposes it, else to
    the empty path rendered as ``"<root>"``.
    """
    path = list(error.absolute_path)
    if not path:
        # ``required`` failures carry the missing key in validator_value context.
        if error.validator == "required" and error.validator_value:
            missing = [k for k in error.validator_value if k not in (error.instance or {})]
            if missing:
                return missing[0]
        return "<root>"
    return ".".join(str(p) for p in path)


def _validate_against_compiled(payload: Any, compiled_schema: dict[str, Any]) -> list[dict]:
    """Run jsonschema Draft 2020-12 and map failures to field-level errors.

    The ``x-medialake-capabilities`` block is an ``x-`` extension keyword and is
    ignored by the Draft 2020-12 meta-schema, so it never affects validation.
    """
    validator = Draft202012Validator(compiled_schema)
    errors: list[dict] = []
    for err in sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path)):
        errors.append(
            {
                "field": _error_field_path(err),
                "rule": str(err.validator),
                "message": err.message,
            }
        )
    return errors


def validate_value(
    artifact: CompiledArtifact,
    namespace: str,
    value: Any,
    *,
    is_new_assignment: bool,
) -> NamespaceValidation:
    """Validate one namespace value against its compiled artifact.

    Status semantics (consumer-enforced):

    * **archived** → reject the write (a field-level error, nothing persists);
    * **deprecated** → reject only a **new** assignment; an **existing**
      assignment validates normally but carries a ``SCHEMA-017`` warning;
    * **active** → validate normally.

    Args:
        artifact: The compiled artifact for the namespace's pinned schema.
        namespace: The namespace / schema id being written.
        value: The payload value for this namespace.
        is_new_assignment: ``True`` when this schema is being assigned to the
            resource for the first time (drives the deprecated-schema rule).
    """
    result = NamespaceValidation(namespace=namespace)

    if artifact.schema_status == SchemaStatus.ARCHIVED:
        result.errors.append(
            {
                "field": namespace,
                "rule": "schema_status",
                "message": (
                    f"Schema '{namespace}' is archived and cannot be written (SCHEMA-017)."
                ),
            }
        )
        return result

    if artifact.schema_status == SchemaStatus.DEPRECATED:
        if is_new_assignment:
            result.errors.append(
                {
                    "field": namespace,
                    "rule": "schema_status",
                    "message": (
                        f"Schema '{namespace}' is deprecated; new assignments are "
                        f"not allowed (SCHEMA-017)."
                    ),
                }
            )
            return result
        result.warnings.append(
            {
                "field": namespace,
                "rule": "schema_status",
                "message": (
                    f"Schema '{namespace}' is deprecated; existing assignments "
                    f"keep working (SCHEMA-017)."
                ),
            }
        )

    result.errors.extend(_validate_against_compiled(value, artifact.compiled_schema))
    return result


def validate_patch(
    artifacts: dict[str, CompiledArtifact],
    patch: dict[str, Any],
    *,
    existing_namespaces: set[str] | None = None,
) -> tuple[ComplianceStatus, list[dict], list[dict]]:
    """Validate a schema-scoped patch against resolved artifacts.

    Each top-level key of ``patch`` is a namespace / schema id. A namespace with
    no resolved artifact is **unvalidated** (contributes no error and no
    compliance signal — the entity simply has no pinned compiled schema for it).

    Returns ``(compliance_status, errors, warnings)``:

    * any field error anywhere → ``NON_COMPLIANT`` (the route returns 422 and
      persists nothing);
    * else, if at least one namespace validated against a real artifact →
      ``COMPLIANT``;
    * else (no artifacts at all) → ``UNVALIDATED``.

    Args:
        artifacts: Resolved compiled artifacts keyed by namespace/schema id.
        patch: The schema-scoped patch body.
        existing_namespaces: Namespaces already assigned to the resource; a
            namespace NOT in this set is a *new assignment* for the deprecated
            schema rule. Defaults to empty (all treated as new).
    """
    existing = existing_namespaces or set()
    errors: list[dict] = []
    warnings: list[dict] = []
    validated_any = False

    for namespace, value in patch.items():
        artifact = artifacts.get(namespace)
        if artifact is None:
            # No pinned compiled schema for this namespace — unvalidated.
            continue
        validated_any = True
        outcome = validate_value(
            artifact,
            namespace,
            value,
            is_new_assignment=namespace not in existing,
        )
        errors.extend(outcome.errors)
        warnings.extend(outcome.warnings)

    if errors:
        return ComplianceStatus.NON_COMPLIANT, errors, warnings
    if validated_any:
        return ComplianceStatus.COMPLIANT, errors, warnings
    return ComplianceStatus.UNVALIDATED, errors, warnings
