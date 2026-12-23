"""Prompt Service domain exceptions — carry the ``PROMPTS-NNN`` domain codes.

These extend the shared ``shared_utilities.exceptions`` classes so they keep the
correct HTTP status and are caught by ``register_exception_handlers`` (which
reads ``error_code``/``status_code`` off the instance), while overriding
``error_code`` with the registered ``PROMPTS-NNN`` domain code.

Pure Python (no AWS imports).

"""

from __future__ import annotations

from typing import Any

from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    RateLimitedError,
    ValidationError,
)


class PromptNotFoundError(ConflictError):
    """PROMPTS-001 — prompt does not exist (or belongs to another tenant)."""

    def __init__(self, prompt_id: str) -> None:
        super().__init__(f"Prompt '{prompt_id}' not found")
        self.error_code = "PROMPTS-001"
        self.status_code = 404


class VersionNotFoundError(ConflictError):
    """PROMPTS-002 — version does not exist."""

    def __init__(self, prompt_id: str, version: int) -> None:
        super().__init__(f"Version {version} of prompt '{prompt_id}' not found")
        self.error_code = "PROMPTS-002"
        self.status_code = 404


class AliasNotFoundError(ConflictError):
    """PROMPTS-003 — alias does not exist."""

    def __init__(self, prompt_id: str, alias: str) -> None:
        super().__init__(f"Alias '{alias}' not found for prompt '{prompt_id}'")
        self.error_code = "PROMPTS-003"
        self.status_code = 404


class PromptReferencedError(ConflictError):
    """PROMPTS-004 — prompt is referenced by active pipelines; cannot archive."""

    def __init__(self, prompt_id: str, referencing_pipelines: list[str]) -> None:
        joined = ", ".join(referencing_pipelines) or "one or more pipelines"
        super().__init__(
            f"Prompt '{prompt_id}' is referenced by active pipelines ({joined}); "
            "unbind or disable them before archiving"
        )
        self.error_code = "PROMPTS-004"
        self.referencing_pipelines = referencing_pipelines


class PromptNameExistsError(ConflictError):
    """PROMPTS-005 — prompt name already exists within the tenant."""

    def __init__(self, name: str) -> None:
        super().__init__(f"A prompt named '{name}' already exists in this tenant")
        self.error_code = "PROMPTS-005"


class TemplateSyntaxError(ValidationError):
    """PROMPTS-006 — template syntax error (line/column in the message)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-006"


class SlotValidationError(ValidationError):
    """PROMPTS-007 — provided slot values failed render-time validation."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-007"


class VersionImmutableError(ConflictError):
    """PROMPTS-008 — published versions are immutable."""

    def __init__(self, message: str = "Published versions are immutable") -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-008"


class PromptArchivedError(ConflictError):
    """PROMPTS-009 — prompt is archived; cannot compile or reference."""

    def __init__(self, prompt_id: str) -> None:
        super().__init__(f"Prompt '{prompt_id}' is archived and cannot be compiled")
        self.error_code = "PROMPTS-009"


class CannotDeleteLatestAliasError(ConflictError):
    """PROMPTS-010 — the ``latest`` alias cannot be deleted."""

    def __init__(self) -> None:
        super().__init__("The 'latest' alias is auto-managed and cannot be deleted")
        self.error_code = "PROMPTS-010"


class DeprecatedVersionAliasError(ConflictError):
    """PROMPTS-011 — cannot point a new alias at a deprecated version."""

    def __init__(self, version: int) -> None:
        super().__init__(f"Cannot point an alias at deprecated version {version}")
        self.error_code = "PROMPTS-011"


class RestoreWindowExpiredError(ConflictError):
    """PROMPTS-012 — restore window expired (90 days)."""

    def __init__(self, prompt_id: str) -> None:
        super().__init__(f"Restore window for prompt '{prompt_id}' has expired")
        self.error_code = "PROMPTS-012"


class SystemPromptReadOnlyError(ForbiddenError):
    """PROMPTS-013 — system-owned prompts are read-only."""

    def __init__(self, prompt_id: str) -> None:
        super().__init__(f"Prompt '{prompt_id}' is system-owned and read-only")
        self.error_code = "PROMPTS-013"


class LimitExceededError(RateLimitedError):
    """PROMPTS-015 — a per-tenant/per-prompt resource limit was exceeded."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-015"
        self.message = message


class RenderedOutputTooLargeError(ValidationError):
    """PROMPTS-016 — rendered output exceeds the size limit."""

    def __init__(self, message: str = "Rendered output exceeds the size limit") -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-016"


class ConditionalResolutionError(ValidationError):
    """PROMPTS-017 — a segment conditional could not be resolved."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-017"


class OutputContractError(ValidationError):
    """PROMPTS-018 — the output contract is invalid or unresolvable."""

    def __init__(self, message: str, field: str | None = "outputContract") -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-018"


class VariableSystemOverlapError(ValidationError):
    """PROMPTS-019 — template variables and slots overlap.

    A ``substitute_into`` pointer that targets a slot-bearing field, or a name
    used by both systems. The two systems must stay non-overlapping: one is
    import-time structure, the other is render-time value.
    """

    def __init__(self, message: str, field: str | None = "templateVariables") -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-019"


class BindingGateError(ValidationError):
    """PROMPTS-021 — a required binding is unresolved.

    Carries the ``awaiting_bindings`` payload so a caller can resolve and retry
    rather than having to introspect the prompt.
    """

    def __init__(self, message: str, *, awaiting: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-021"
        self.awaiting_bindings = awaiting or []


class CostGateError(ValidationError):
    """PROMPTS-022 — the output contract's pass count exceeds the tenant threshold.

    The cost gate. Pegasus bills each segment definition as an
    independent full pass over the media, so pass count is a cost multiplier, not
    a formatting detail.
    """

    def __init__(self, message: str, *, pass_count: int = 0, threshold: int = 0) -> None:
        super().__init__(message)
        self.error_code = "PROMPTS-022"
        self.pass_count = pass_count
        self.threshold = threshold


class EntityRefError(ValidationError):
    """PROMPTS-023 — an entity-ref anchor is invalid."""

    def __init__(self, message: str, field: str | None = "entityRefs") -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-023"


class SegmentDefinitionError(ValidationError):
    """PROMPTS-024 — segment-definition decomposition is invalid.

    Raised by consolidation validation at publish: definitions with identical
    field shapes must be collapsed into one definition carrying a ``type`` enum,
    because each definition is billed as a separate pass.
    """

    def __init__(self, message: str, field: str | None = "segmentDefinitions") -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-024"


class PromptSlugExistsError(ConflictError):
    """PROMPTS-026 — the requested slug is already a prompt reference in this tenant.

    Only raised for an *authored* slug: a slug derived from a name is
    disambiguated instead, because nothing has been told the derived value yet.
    """

    def __init__(self, slug: str) -> None:
        super().__init__(f"A prompt with slug '{slug}' already exists in this tenant")
        self.error_code = "PROMPTS-026"


class InvalidSlugError(ValidationError):
    """PROMPTS-027 — an authored slug does not match the slug grammar."""

    def __init__(self, slug: str) -> None:
        super().__init__(
            f"Slug '{slug}' is invalid: use lowercase letters, digits and single hyphens, "
            "no leading or trailing hyphen, at most 60 characters",
            field="slug",
        )
        self.error_code = "PROMPTS-027"


class AmbiguousPromptReferenceError(ConflictError):
    """PROMPTS-028 — a slug reference matches more than one prompt.

    Only reachable for prompts created before slugs were unique, which were free
    to share one. The remedy is a rename of all but one, which re-derives a
    distinct slug while the prompt is unpublished — or an explicit id reference.
    """

    def __init__(self, ref: str, prompt_ids: list[str]) -> None:
        super().__init__(
            f"Reference '{ref}' matches {len(prompt_ids)} prompts ({', '.join(prompt_ids)}); "
            "reference one by id or rename the others"
        )
        self.error_code = "PROMPTS-028"
        self.prompt_ids = prompt_ids


class ExecutionNotFoundError(ConflictError):
    """PROMPTS-029 — no raw execution record with that id for this prompt.

    Expected for an invocation older than the raw-record retention window, which
    is why the message says so: the usage rollups outlive the records they were
    built from, so a prompt can legitimately report usage for a period whose
    individual executions (and their compiled prompts) have expired.
    """

    def __init__(self, prompt_id: str, execution_id: str, retention_days: int) -> None:
        super().__init__(
            f"Execution '{execution_id}' not found for prompt '{prompt_id}'. Raw execution "
            f"records are kept for {retention_days} days after the invocation."
        )
        self.error_code = "PROMPTS-029"
        self.status_code = 404


# ---------------------------------------------------------------------------
# Prompts v3 (semantic versions, labels, bindings, the extended body grammar)
# ---------------------------------------------------------------------------


class PartialNotAvailableError(ValidationError):
    """PROMPTS-030 — ``{{> name}}`` is reserved for including prompts."""

    def __init__(self, line: int, column: int) -> None:
        super().__init__(
            f"Including prompts is not available yet ('{{{{> }}}}' at line {line}, column {column})"
        )
        self.error_code = "PROMPTS-030"


class VariantsNotAvailableError(ValidationError):
    """PROMPTS-031 — ``variants`` is reserved for model-specific bodies."""

    def __init__(self) -> None:
        super().__init__("Model-specific variants are not available yet", field="variants")
        self.error_code = "PROMPTS-031"


class ContentValidationError(ValidationError):
    """PROMPTS-032 — the prompt content is not storable as declared."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "PROMPTS-032"


class LabelNotFoundError(ConflictError):
    """PROMPTS-033 — label does not exist on the prompt."""

    def __init__(self, prompt_id: str, label: str) -> None:
        super().__init__(f"Label '{label}' not found for prompt '{prompt_id}'")
        self.error_code = "PROMPTS-033"
        self.status_code = 404


class LabelReadOnlyError(ConflictError):
    """PROMPTS-034 — ``latest`` is managed by publish and cannot be written."""

    def __init__(self, label: str = "latest") -> None:
        super().__init__(f"The '{label}' label is managed by publish and is read-only")
        self.error_code = "PROMPTS-034"


class InsufficientBumpError(ValidationError):
    """PROMPTS-035 — the requested bump is below the computed minimum."""

    def __init__(self, requested: str, computed: str) -> None:
        super().__init__(
            f"A '{requested}' bump is too small: the signature changes need at least "
            f"a '{computed}' bump",
            field="bump",
        )
        self.error_code = "PROMPTS-035"
        self.status_code = 422


class LabelInUseError(ConflictError):
    """PROMPTS-036 — pipeline bindings use the label; it cannot be deleted."""

    def __init__(self, label: str, bindings: list[str]) -> None:
        joined = ", ".join(bindings) or "one or more pipelines"
        super().__init__(f"Label '{label}' is used by pipeline bindings ({joined})")
        self.error_code = "PROMPTS-036"
        self.bindings = bindings


class LabelMoveNeedsConfirmationError(ConflictError):
    """PROMPTS-037 — moving a label that bindings use needs ``confirm``."""

    def __init__(self, label: str, bindings: list[str]) -> None:
        super().__init__(
            f"Label '{label}' is used by {len(bindings)} pipeline binding(s); "
            "confirm the move to continue"
        )
        self.error_code = "PROMPTS-037"
        self.bindings = bindings


class NoMatchingVersionError(ConflictError):
    """PROMPTS-038 — no published version satisfies the reference."""

    def __init__(self, prompt_id: str, reference: str) -> None:
        super().__init__(f"No published version of prompt '{prompt_id}' matches '{reference}'")
        self.error_code = "PROMPTS-038"
        self.status_code = 404


class ImportOnlyFieldError(ForbiddenError):
    """PROMPTS-039 — ``version`` on publish is accepted only from the Templates destination."""

    def __init__(self) -> None:
        super().__init__("An explicit publish version is accepted only from a template import")
        self.error_code = "PROMPTS-039"


class MajorPublishNeedsPersonError(ForbiddenError):
    """PROMPTS-040 — a major bump cannot be published by a service principal alone."""

    def __init__(self) -> None:
        super().__init__(
            "A major version must be published by a person from the prompt page; "
            "the draft has been saved"
        )
        self.error_code = "PROMPTS-040"
