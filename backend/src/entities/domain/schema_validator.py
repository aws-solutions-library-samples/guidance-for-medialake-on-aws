"""Domain-pure compiled-schema validation core — Entity parity.

Mirror of ``assets.domain.schema_validator``: the validation *decision* logic,
with no AWS and no I/O. Given a compiled JSON Schema artifact (the immutable
class — resolved fields + the ``x-medialake-capabilities`` block) and a payload,
it:

* validates the payload against the compiled schema (jsonschema Draft 2020-12)
  and produces **field-level** errors ``[{field, rule, message}]``;
* enforces **schema-status semantics** (consumer-side):
  an **archived** schema rejects every write; a **deprecated** schema keeps
  accepting writes with a ``SCHEMA-017`` warning;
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

import ast
import re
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

#: Rules that name keys a closed object refuses.
_CLOSURE_RULES = frozenset({"unevaluatedProperties", "additionalProperties"})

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


_UNEXPECTED = re.compile(r"\((.*) (?:was|were) unexpected\)\s*$")


def _unexpected_keys(error: Any) -> list[str]:
    """The keys a closure error (``unevaluatedProperties`` / ``additionalProperties``) names.

    jsonschema words the error ``Unevaluated properties are not allowed ('a', 'b' were
    unexpected)``; the names are a ``repr`` list, so they parse back with ``literal_eval``.
    Returns ``[]`` when the message has another shape, and the caller reports the error whole.
    """
    match = _UNEXPECTED.search(str(error.message))
    if match is None:
        return []
    try:
        parsed = ast.literal_eval(f"({match.group(1)},)")
    except (ValueError, SyntaxError):
        return []
    return [k for k in parsed if isinstance(k, str)]


def _validate_against_compiled(payload: Any, compiled_schema: dict[str, Any]) -> list[dict]:
    """Run jsonschema Draft 2020-12 and map failures to field-level errors.

    The ``x-medialake-capabilities`` block is an ``x-`` extension keyword and is
    ignored by the Draft 2020-12 meta-schema, so it never affects validation.

    A closed object that is given a key it does not name yields ONE error per key (field = the
    key, rule ``unevaluatedProperties``), so the caller can name each refused key.
    """
    validator = Draft202012Validator(compiled_schema)
    errors: list[dict] = []
    for err in sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path)):
        if err.validator in _CLOSURE_RULES:
            keys = _unexpected_keys(err)
            if keys:
                prefix = [str(p) for p in err.absolute_path]
                for key in keys:
                    errors.append(
                        {
                            "field": ".".join([*prefix, key]),
                            "rule": str(err.validator),
                            "message": f"'{key}' is not a field of this block (the block is closed)",
                        }
                    )
                continue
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
) -> NamespaceValidation:
    """Validate one namespace value against its compiled artifact.

    Status semantics (consumer-enforced):

    * **archived** → reject the write (a field-level error, nothing persists);
    * **deprecated** → validate normally and carry a ``SCHEMA-017`` warning (an archived or
      draft-only block never reaches here: the namespace rule refuses it first);
    * **active** → validate normally.

    Args:
        artifact: The compiled artifact for the namespace's block, at the major the
            namespace config resolved.
        namespace: The namespace being written.
        value: The value to check (the value that will be stored).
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
        result.warnings.append(
            {
                "field": namespace,
                "rule": "schema_status",
                "message": (
                    f"Schema '{namespace}' is deprecated; writes keep working until a "
                    f"newer major is published (SCHEMA-017)."
                ),
            }
        )

    result.errors.extend(_validate_against_compiled(value, artifact.compiled_schema))
    return result


def _top_level(field_path: str) -> str:
    """The first segment of a dotted error path (``a.b.0`` -> ``a``)."""
    return field_path.split(".", 1)[0]


def validate_patch(
    artifacts: dict[str, CompiledArtifact],
    patch: dict[str, Any],
    *,
    sent_keys: dict[str, frozenset[str]] | None = None,
) -> tuple[ComplianceStatus, list[dict], list[dict]]:
    """Validate namespace values against resolved artifacts.

    Each top-level key of ``patch`` is a namespace, its value the value to be STORED (the
    caller merges a patch into the current value first). A namespace with no resolved
    artifact is **unvalidated** (contributes no error and no compliance signal).

    Returns ``(compliance_status, errors, warnings)``:

    * any field error anywhere → ``NON_COMPLIANT`` (the route returns 422 and
      persists nothing);
    * else, if at least one namespace validated against a real artifact →
      ``COMPLIANT``;
    * else (no artifacts at all) → ``UNVALIDATED``.

    Args:
        artifacts: Resolved compiled artifacts keyed by namespace.
        patch: Namespace → the merged value to check.
        sent_keys: For a namespace that already holds a value, the keys the write sent. An error
            whose top-level field is a key the write did NOT send is dropped: a stored value
            that no longer fits a field named later (or a required field the write leaves
            alone) is not this write's failure. A namespace absent here is checked whole.
    """
    errors: list[dict] = []
    warnings: list[dict] = []
    validated_any = False

    for namespace, value in patch.items():
        artifact = artifacts.get(namespace)
        if artifact is None:
            continue
        validated_any = True
        outcome = validate_value(artifact, namespace, value)
        sent = (sent_keys or {}).get(namespace)
        if sent is None:
            errors.extend(outcome.errors)
        else:
            errors.extend(
                e
                for e in outcome.errors
                if e["rule"] == "schema_status"
                or e["field"] == "<root>"
                or _top_level(e["field"]) in sent
            )
        warnings.extend(outcome.warnings)

    if errors:
        return ComplianceStatus.NON_COMPLIANT, errors, warnings
    if validated_any:
        return ComplianceStatus.COMPLIANT, errors, warnings
    return ComplianceStatus.UNVALIDATED, errors, warnings
