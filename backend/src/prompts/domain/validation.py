"""Prompt Service v2 domain validation — pure Python, no AWS imports.

Covers the segment/slot/template-variable shape rules, the two-variable-system
separation, output-contract and segment-definition validation,
entity-ref rules, and the binding and cost gates applied at publish.

"""

from __future__ import annotations

import re
from typing import Any

from domain.errors import (
    BindingGateError,
    CostGateError,
    EntityRefError,
    OutputContractError,
    SegmentDefinitionError,
    SlotValidationError,
    VariableSystemOverlapError,
)
from domain.models import (
    CapabilityRequirements,
    EnforcementMode,
    InputModality,
    OutputContract,
    OutputModality,
    PiiPolicy,
    PromptCategory,
    PromptContent,
    Segment,
    SegmentContentType,
    SegmentDefinition,
    SegmentRole,
    Slot,
    SlotSourceBinding,
    SlotType,
    TemplateVariable,
)

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

MAX_PROMPTS_PER_TENANT = 1000
MAX_VERSIONS_PER_PROMPT = 100
MAX_SEGMENTS = 100
MAX_SLOTS = 50
MAX_TEMPLATE_VARIABLES = 50
MAX_ALIASES = 10
MAX_TAGS = 20
MAX_NAME_LEN = 100
MAX_SEGMENT_BODY_LEN = 100_000
MAX_TOTAL_BODY_LEN = 500_000
MAX_ENTITY_REFS_PER_SEGMENT = 10

# Pegasus hard limits — validated here at publish so an author sees
# the problem in the editor, and re-checked at translation in the Models Service
# because a destination may be chosen after publish.
MAX_SEGMENT_DEFINITIONS = 20
MAX_ENUM_VALUES_PER_SEGMENT = 100
MAX_FIELDS_PER_SEGMENT = 20

# Default per-tenant cost-gate threshold: how many independent full passes over
# the media a single prompt may request before it needs explicit approval.
DEFAULT_MAX_PASS_COUNT = 6

_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_ENTITY_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_RESERVED_ALIASES = {"latest"}

_MEDIA_CONTENT_TYPES = {
    SegmentContentType.IMAGE_REF: InputModality.IMAGE,
    SegmentContentType.VIDEO_REF: InputModality.VIDEO,
    SegmentContentType.AUDIO_REF: InputModality.AUDIO,
    SegmentContentType.FILE_REF: InputModality.FILE,
}


# ---------------------------------------------------------------------------
# Slots (render-time values)
# ---------------------------------------------------------------------------


def validate_slots(slots: list[Slot]) -> None:
    """Validate slot declarations and limits."""
    if len(slots) > MAX_SLOTS:
        raise SlotValidationError(f"A prompt may declare at most {MAX_SLOTS} slots", field="slots")
    seen: set[str] = set()
    for slot in slots:
        if not _NAME_RE.match(slot.name):
            raise SlotValidationError(
                f"Slot name '{slot.name}' must match ^[a-zA-Z_][a-zA-Z0-9_]*$", field="slots"
            )
        if slot.name in seen:
            raise SlotValidationError(f"Duplicate slot name '{slot.name}'", field="slots")
        seen.add(slot.name)

        if slot.source_binding == SlotSourceBinding.STATIC and slot.default is None:
            raise SlotValidationError(
                f"Slot '{slot.name}' is bound to 'static' and must declare a default",
                field=slot.name,
            )
        if slot.max_length is not None and slot.max_length < 1:
            raise SlotValidationError(f"Slot '{slot.name}' maxLength must be >= 1", field=slot.name)
        if slot.max_tokens is not None and slot.max_tokens < 1:
            raise SlotValidationError(f"Slot '{slot.name}' maxTokens must be >= 1", field=slot.name)


def validate_and_merge_slots(
    slots: list[Slot],
    provided: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Validate provided slot values, apply defaults and PII policy.

    Returns ``(values, redacted)`` where ``redacted`` names the slots whose value
    was replaced by a redaction marker. Raises :class:`SlotValidationError`
    (PROMPTS-007) on a missing required value or a constraint violation, and on a
    value supplied for a ``pii_policy=reject`` slot that appears to carry PII.
    """
    values: dict[str, Any] = {}
    redacted: list[str] = []

    for slot in slots:
        value = provided.get(slot.name)
        if value is None:
            if slot.required and slot.default is None:
                raise SlotValidationError(
                    f"Required slot '{slot.name}' was not provided", field=slot.name
                )
            value = slot.default

        if value is not None:
            _validate_slot_value(slot, value)
            value, was_redacted = _apply_pii_policy(slot, value)
            if was_redacted:
                redacted.append(slot.name)
            value = _apply_length_bounds(slot, value)

        values[slot.name] = value

    return values, redacted


def _validate_slot_value(slot: Slot, value: Any) -> None:
    """Validate a single provided slot value against its declaration."""
    if slot.type == SlotType.STRING:
        if not isinstance(value, str):
            raise SlotValidationError(f"Slot '{slot.name}' must be a string", field=slot.name)
        if slot.allowed_values is not None and value not in slot.allowed_values:
            raise SlotValidationError(
                f"Slot '{slot.name}' must be one of {slot.allowed_values}", field=slot.name
            )
    elif slot.type == SlotType.NUMBER:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SlotValidationError(f"Slot '{slot.name}' must be a number", field=slot.name)
        if slot.min is not None and value < slot.min:
            raise SlotValidationError(f"Slot '{slot.name}' must be >= {slot.min}", field=slot.name)
        if slot.max is not None and value > slot.max:
            raise SlotValidationError(f"Slot '{slot.name}' must be <= {slot.max}", field=slot.name)
    elif slot.type == SlotType.BOOLEAN:
        if not isinstance(value, bool):
            raise SlotValidationError(f"Slot '{slot.name}' must be a boolean", field=slot.name)
    elif slot.type == SlotType.ARRAY:
        if not isinstance(value, list):
            raise SlotValidationError(f"Slot '{slot.name}' must be an array", field=slot.name)
        if slot.min_items is not None and len(value) < slot.min_items:
            raise SlotValidationError(
                f"Slot '{slot.name}' must have at least {slot.min_items} items", field=slot.name
            )
        if slot.max_items is not None and len(value) > slot.max_items:
            raise SlotValidationError(
                f"Slot '{slot.name}' must have at most {slot.max_items} items", field=slot.name
            )
    elif slot.type == SlotType.OBJECT and not isinstance(value, dict):
        raise SlotValidationError(f"Slot '{slot.name}' must be an object", field=slot.name)


# Conservative PII shapes. This is a policy backstop, not a PII detector: it
# catches the obvious cases so a ``reject`` slot fails loudly rather than
# silently forwarding an SSN or card number to a third-party destination.
_PII_PATTERNS = (
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # US SSN
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),  # payment card
    re.compile(r"\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"),  # email
    re.compile(r"\b(?:\+?\d{1,2}[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}\b"),  # phone
)
REDACTION_MARKER = "[REDACTED]"


def _looks_like_pii(text: str) -> bool:
    return any(pattern.search(text) for pattern in _PII_PATTERNS)


def _apply_pii_policy(slot: Slot, value: Any) -> tuple[Any, bool]:
    """Apply a slot's PII policy, returning ``(value, was_redacted)``.

    Walks into arrays and objects: an array slot carrying transcript cues holds
    exactly the free text the policy exists for, and a check that only saw
    top-level strings let every one of those through unscanned. Keys are not
    scanned (they are structure, not content); numbers and booleans cannot
    carry the patterns.
    """
    if slot.pii_policy == PiiPolicy.ALLOW:
        return value, False
    if not _contains_pii(value):
        return value, False
    if slot.pii_policy == PiiPolicy.REJECT:
        raise SlotValidationError(
            f"Slot '{slot.name}' has piiPolicy=reject and the provided value appears "
            "to contain personally identifiable information",
            field=slot.name,
        )
    return _redact(value), True


def _contains_pii(value: Any) -> bool:
    if isinstance(value, str):
        return _looks_like_pii(value)
    if isinstance(value, list):
        return any(_contains_pii(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_pii(item) for item in value.values())
    return False


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        redacted = value
        for pattern in _PII_PATTERNS:
            redacted = pattern.sub(REDACTION_MARKER, redacted)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    return value


def _apply_length_bounds(slot: Slot, value: Any) -> Any:
    """Truncate a string slot value to its declared bounds.

    ``max_tokens`` is applied via the same ``chars/4`` heuristic the renderer
    uses for estimates — an approximation, deliberately, because the real
    tokenizer is destination-specific and the Prompt Service must not know which
    destination will be chosen.
    """
    if not isinstance(value, str):
        return value
    limit = slot.max_length
    if slot.max_tokens is not None:
        token_chars = slot.max_tokens * 4
        limit = token_chars if limit is None else min(limit, token_chars)
    if limit is not None and len(value) > limit:
        return value[:limit]
    return value


# ---------------------------------------------------------------------------
# Template variables (import-time structure) + system separation
# ---------------------------------------------------------------------------

# Structural pointers a template variable may target. A pointer into a slot's
# declaration is rejected: that is the other variable system's territory.
_SUBSTITUTABLE_PREFIXES = (
    "segments[",
    "output_contract.",
    "invocation_context.",
    "metadata.",
)
_SLOT_OWNED_POINTER_RE = re.compile(r"^slots\b|(^|\.)source_binding\b|(^|\.)pii_policy\b")


def validate_template_variables(
    template_variables: list[TemplateVariable],
    slots: list[Slot],
) -> None:
    """Validate template variables and enforce non-overlap with slots.

    Raises :class:`VariableSystemOverlapError` (PROMPTS-019) when a
    ``substitute_into`` pointer targets slot-owned territory or when a name is
    used by both systems.
    """
    if len(template_variables) > MAX_TEMPLATE_VARIABLES:
        raise VariableSystemOverlapError(
            f"A prompt may declare at most {MAX_TEMPLATE_VARIABLES} template variables"
        )

    slot_names = {slot.name for slot in slots}
    seen: set[str] = set()

    for var in template_variables:
        if not _NAME_RE.match(var.name):
            raise VariableSystemOverlapError(
                f"Template variable name '{var.name}' must match ^[a-zA-Z_][a-zA-Z0-9_]*$"
            )
        if var.name in seen:
            raise VariableSystemOverlapError(f"Duplicate template variable '{var.name}'")
        seen.add(var.name)

        if var.name in slot_names:
            raise VariableSystemOverlapError(
                f"'{var.name}' is declared as both a template variable and a slot. "
                "Template variables substitute structure at import time; slots inject "
                "values at render time. A name must belong to exactly one system."
            )

        pointer = (var.substitute_into or "").strip()
        if not pointer:
            raise VariableSystemOverlapError(
                f"Template variable '{var.name}' must declare a substituteInto pointer"
            )
        if _SLOT_OWNED_POINTER_RE.search(pointer):
            raise VariableSystemOverlapError(
                f"Template variable '{var.name}' targets '{pointer}', which is a "
                "render-time slot field. Structural substitution cannot rewrite a "
                "slot's binding — use a slot instead."
            )
        if not pointer.startswith(_SUBSTITUTABLE_PREFIXES):
            raise VariableSystemOverlapError(
                f"Template variable '{var.name}' targets '{pointer}', which is not a "
                f"substitutable structural field. Allowed prefixes: "
                f"{', '.join(_SUBSTITUTABLE_PREFIXES)}"
            )


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------


def validate_segments(segments: list[Segment]) -> None:
    """Validate segment shape, limits, and per-content-type requirements."""
    if not segments:
        raise SlotValidationError("A prompt must declare at least one segment", field="segments")
    if len(segments) > MAX_SEGMENTS:
        raise SlotValidationError(
            f"A prompt may declare at most {MAX_SEGMENTS} segments", field="segments"
        )

    seen_ids: set[str] = set()
    total_len = 0

    for seg in segments:
        if seg.segment_id:
            if seg.segment_id in seen_ids:
                raise SlotValidationError(
                    f"Duplicate segment id '{seg.segment_id}'", field="segments"
                )
            seen_ids.add(seg.segment_id)

        body_len = len(seg.template_body or "")
        if body_len > MAX_SEGMENT_BODY_LEN:
            raise SlotValidationError(
                f"Segment '{seg.segment_id}' body exceeds {MAX_SEGMENT_BODY_LEN} characters",
                field="segments",
            )
        total_len += body_len

        _validate_segment_content(seg)

    if total_len > MAX_TOTAL_BODY_LEN:
        raise SlotValidationError(
            f"Total segment body length exceeds {MAX_TOTAL_BODY_LEN} characters", field="segments"
        )


def _validate_segment_content(seg: Segment) -> None:
    """Validate the fields a segment's content type requires."""
    label = seg.segment_id or f"order {seg.order}"

    if seg.content_type == SegmentContentType.SCHEMA_REF:
        if seg.schema_ref is None:
            raise OutputContractError(
                f"Segment '{label}' has contentType=schema_ref and must declare schemaRef",
                field="segments",
            )
        if seg.render_as is None:
            raise OutputContractError(
                f"Segment '{label}' has contentType=schema_ref and must declare renderAs "
                "(jsonSchemaVerbatim, naturalLanguageSummary or exampleInstance)",
                field="segments",
            )
        _validate_schema_ref_fields(seg.schema_ref.block_id, seg.schema_ref.major, label)

    elif seg.content_type == SegmentContentType.JSON_SCHEMA:
        if not isinstance(seg.json_schema, dict) or not seg.json_schema:
            raise OutputContractError(
                f"Segment '{label}' has contentType=json_schema and must carry a "
                "non-empty jsonSchema",
                field="segments",
            )

    elif seg.content_type == SegmentContentType.OUTPUT_CONTRACT:
        # Nothing to check on the segment itself: it carries an optional prose
        # prefix and a render_as. Whether the content HAS a contract to render is
        # a content-level rule (``validate_output_contract_segments``), because a
        # segment cannot see its siblings.
        pass

    elif seg.content_type == SegmentContentType.ENTITY_REF:
        if not seg.entity_refs:
            raise EntityRefError(
                f"Segment '{label}' has contentType=entity_ref and must declare at least "
                "one entityRef"
            )
        if len(seg.entity_refs) > MAX_ENTITY_REFS_PER_SEGMENT:
            raise EntityRefError(
                f"Segment '{label}' declares more than {MAX_ENTITY_REFS_PER_SEGMENT} entity refs"
            )
        seen_names: set[str] = set()
        for ref in seg.entity_refs:
            if not _ENTITY_NAME_RE.match(ref.name):
                raise EntityRefError(
                    f"Entity ref name '{ref.name}' in segment '{label}' must match "
                    "^[a-zA-Z0-9_-]{1,64}$ — the name is interpolated into the prompt "
                    "as <@name> and must not need escaping"
                )
            if ref.name in seen_names:
                raise EntityRefError(f"Duplicate entity ref name '{ref.name}' in segment '{label}'")
            seen_names.add(ref.name)

    elif seg.content_type in _MEDIA_CONTENT_TYPES and not (seg.media_url or seg.template_body):
        raise SlotValidationError(
            f"Segment '{label}' has contentType={seg.content_type.value} and must carry a "
            "mediaUrl or a templateBody that renders one",
            field="segments",
        )


def _validate_schema_ref_fields(block_id: str, major: int, label: str) -> None:
    if not block_id:
        raise OutputContractError(f"schemaRef in '{label}' requires a blockId")
    if major < 1:
        raise OutputContractError(f"schemaRef in '{label}' requires a MAJOR >= 1")


# ---------------------------------------------------------------------------
# Output contract + segment definitions
# ---------------------------------------------------------------------------


def validate_output_contract_segments(content: PromptContent) -> None:
    """An ``output_contract`` segment needs a contract to render.

    Raises :class:`OutputContractError` (PROMPTS-018) when a segment asks to render
    the prompt's contract and the content declares none — the segment would render
    to nothing, and a model told "conform to the structure below" with nothing
    below is worse than one told nothing.
    """
    asks = [
        seg for seg in content.segments if seg.content_type == SegmentContentType.OUTPUT_CONTRACT
    ]
    if not asks:
        return
    contract = content.output_contract
    if contract is not None and contract.time_source == "transcript_cues":
        # Renders the generated timelines, which need only the definitions.
        return
    if contract is None or (contract.json_schema is None and contract.schema_ref is None):
        labels = ", ".join(seg.segment_id or f"segment@{seg.order}" for seg in asks)
        raise OutputContractError(
            f"Segment(s) {labels} render the prompt's output contract, but the prompt declares "
            "no outputContract with a jsonSchema or schemaRef to render",
            field="segments",
        )


def validate_output_contract(contract: OutputContract | None) -> None:
    """Validate an output-conformance contract's shape.

    Resolution of a ``schema_ref`` against the Schema Service happens in the
    service layer; here we check only the binding shape and the Pegasus
    decomposition rules.
    """
    if contract is None:
        return

    has_ref = contract.schema_ref is not None
    has_inline = isinstance(contract.json_schema, dict) and bool(contract.json_schema)

    # A segment contract whose every definition is schema-bound carries its shape in the
    # blocks it binds; publish derives the documentary jsonSchema from them.
    all_bound = bool(contract.segment_definitions) and all(
        d.schema_binding is not None for d in contract.segment_definitions
    )
    # Under transcript_cues the answer schema is ALWAYS generated from the definitions
    # (bound or not): the timelines, the cue-time rule and the schema come from one place.
    transcript = contract.time_source == "transcript_cues"
    if (
        not has_ref
        and not has_inline
        and not transcript
        and not (
            contract.enforcement_mode == EnforcementMode.SEGMENT_DEFINITION_ARRAY and all_bound
        )
    ):
        raise OutputContractError(
            "An output contract must carry either a schemaRef or a non-empty jsonSchema"
        )
    if has_ref and has_inline:
        raise OutputContractError(
            "An output contract must carry exactly one of schemaRef or jsonSchema, not both. "
            "A pinned schema and an inline copy would drift apart."
        )
    if has_ref:
        ref = contract.schema_ref
        assert ref is not None  # narrowed by has_ref
        if not ref.block_id:
            raise OutputContractError("schemaRef requires a blockId")
        if ref.major < 1:
            raise OutputContractError("schemaRef requires a MAJOR >= 1")

    if contract.pass_count < 1:
        raise OutputContractError("passCount must be >= 1")

    if transcript:
        if contract.enforcement_mode == EnforcementMode.SEGMENT_DEFINITION_ARRAY:
            raise OutputContractError(
                "timeSource=transcript_cues asks a text model for timelines over a "
                "transcript; segment_definition_array is the video-model request shape "
                "(TwelveLabs Pegasus). Use native_structured_output."
            )
        if has_ref:
            raise OutputContractError(
                "timeSource=transcript_cues generates its answer schema from the segment "
                "definitions; a schemaRef would be a second, drifting copy"
            )
        validate_segment_definitions(contract.segment_definitions)
        if contract.pass_count != 1:
            raise OutputContractError(
                "timeSource=transcript_cues answers every timeline in one call; passCount must be 1"
            )
        for definition in contract.segment_definitions:
            if definition.time_ranges:
                raise OutputContractError(
                    f"Segment definition '{definition.name}' narrows timeRanges, which only a "
                    "video model honours; a transcript method reads the cues it is given"
                )
        return

    if contract.enforcement_mode == EnforcementMode.SEGMENT_DEFINITION_ARRAY:
        validate_segment_definitions(contract.segment_definitions)
        if contract.pass_count != len(contract.segment_definitions):
            raise OutputContractError(
                f"passCount ({contract.pass_count}) must equal the number of segment "
                f"definitions ({len(contract.segment_definitions)}) — each definition is "
                "billed as an independent full pass over the media"
            )
    elif contract.segment_definitions:
        raise OutputContractError(
            "segmentDefinitions are only valid with enforcementMode=segment_definition_array"
        )


def validate_segment_definitions(definitions: list[SegmentDefinition]) -> None:
    """Validate Pegasus-style segment definitions, including consolidation.

    Enforces the destination's hard limits at publish (20 definitions, 20 fields
    and 100 enum values per definition) *and* the consolidation rule: two
    definitions with identical field shapes must be collapsed into one carrying a
    ``type`` enum, because each definition costs a full pass over the media.
    """
    if not definitions:
        raise SegmentDefinitionError(
            "enforcementMode=segment_definition_array requires at least one segment definition"
        )
    if len(definitions) > MAX_SEGMENT_DEFINITIONS:
        raise SegmentDefinitionError(
            f"At most {MAX_SEGMENT_DEFINITIONS} segment definitions are supported "
            f"(got {len(definitions)})"
        )

    seen_names: set[str] = set()
    shapes: dict[tuple[str, ...], list[str]] = {}

    for definition in definitions:
        if not definition.name:
            raise SegmentDefinitionError("Every segment definition must have a name")
        if definition.name in seen_names:
            raise SegmentDefinitionError(f"Duplicate segment definition '{definition.name}'")
        seen_names.add(definition.name)

        if definition.schema_binding is not None:
            if not definition.schema_binding.namespace.strip():
                raise SegmentDefinitionError(
                    f"Segment definition '{definition.name}' binds a schema with no namespace"
                )
            if not definition.field_guidance:
                raise SegmentDefinitionError(
                    f"Segment definition '{definition.name}' binds "
                    f"{definition.schema_binding.namespace} but guides no field; name the "
                    "block fields to extract in fieldGuidance"
                )
            # The shape is the guided field set: `fields` is derived from it at publish.
            fields = {name: {} for name in definition.field_guidance}
        else:
            if definition.field_guidance:
                raise SegmentDefinitionError(
                    f"Segment definition '{definition.name}' has fieldGuidance but no "
                    "schemaBinding; guidance is applied to a bound block's fields"
                )
            fields = definition.fields or {}
        if len(fields) > MAX_FIELDS_PER_SEGMENT:
            raise SegmentDefinitionError(
                f"Segment definition '{definition.name}' declares {len(fields)} fields; "
                f"at most {MAX_FIELDS_PER_SEGMENT} are supported"
            )
        for field_name, spec in fields.items():
            enum_values = spec.get("enum") if isinstance(spec, dict) else None
            if isinstance(enum_values, list) and len(enum_values) > MAX_ENUM_VALUES_PER_SEGMENT:
                raise SegmentDefinitionError(
                    f"Field '{field_name}' in segment definition '{definition.name}' declares "
                    f"{len(enum_values)} enum values; at most "
                    f"{MAX_ENUM_VALUES_PER_SEGMENT} are supported"
                )
        if definition.max_tokens is not None and definition.max_tokens < 1:
            raise SegmentDefinitionError(
                f"Segment definition '{definition.name}' maxTokens must be >= 1"
            )

        shape = _field_shape(fields)
        shapes.setdefault(shape, []).append(definition.name)

    duplicates = {shape: names for shape, names in shapes.items() if len(names) > 1}
    if duplicates:
        collided = "; ".join(", ".join(names) for names in duplicates.values())
        raise SegmentDefinitionError(
            f"Segment definitions with identical field shapes must be consolidated into one "
            f"definition with a 'type' enum: {collided}. Each definition is billed as an "
            "independent full pass over the media, so duplicated shapes multiply cost for "
            "no additional information."
        )


def _field_shape(fields: dict[str, Any]) -> tuple[str, ...]:
    """A comparable signature of a definition's field shape.

    Field *names* and declared types, ignoring descriptions and enum members —
    two definitions differing only in their enum values still ask the destination
    the same structural question and should be one definition with a type
    discriminator.
    """
    parts: list[str] = []
    for name in sorted(fields):
        spec = fields[name]
        declared = spec.get("type", "string") if isinstance(spec, dict) else "string"
        parts.append(f"{name}:{declared}")
    return tuple(parts)


# ---------------------------------------------------------------------------
# Capability requirements — derived, never hand-authored
# ---------------------------------------------------------------------------


def derive_capability_requirements(content: PromptContent) -> CapabilityRequirements:
    """Compute a prompt's destination capability requirements from its content.

    Derived rather than declared: a hand-maintained flag drifts from the template
    the moment someone edits a segment, and the capability gate would then pass a
    prompt the destination cannot actually run.
    """
    segments = content.segments
    # ``none`` is not a role a destination has to support — it is the absence of
    # one — so it never counts toward the role requirement.
    roles = {seg.role for seg in segments} - {SegmentRole.NONE}

    # More than one distinct role means the destination has to keep them apart.
    # A single explicit system segment does too: a destination without roles has
    # nowhere to put a system instruction.
    needs_roles = len(roles) > 1 or SegmentRole.SYSTEM in roles

    needs_multimodal = any(
        seg.content_type in _MEDIA_CONTENT_TYPES
        or seg.content_type == SegmentContentType.ENTITY_REF
        for seg in segments
    ) or bool(set(content.modality_io.input) - {InputModality.TEXT})

    contract = content.output_contract
    needs_json_output = bool(contract) or OutputModality.JSON in content.modality_io.output

    # ``segment_definition_array`` implies the capability on its own, with no
    # regard for whether any definition happens to carry a time range. The mode is
    # structurally Pegasus-shaped — it is the only enforcement mode any destination
    # profile lists alongside ``supportsTimeBasedSegmentation`` — so keying off
    # ``time_ranges`` would derive ``False`` for a mode no other destination can
    # honour, and the capability gate would then route it somewhere it cannot run.
    #
    # A transcript_cues contract produces timecoded segments WITHOUT the capability: the
    # times come from the transcript it is given, so any text model can answer it.
    transcript_timelines = contract is not None and contract.time_source == "transcript_cues"
    needs_time_based_segmentation = not transcript_timelines and (
        OutputModality.TIMECODED_SEGMENTS in content.modality_io.output
        or content.category == PromptCategory.VIDEO_ANALYSIS
        or (
            contract is not None
            and contract.enforcement_mode == EnforcementMode.SEGMENT_DEFINITION_ARRAY
        )
    )

    needs_entity_anchor = any(seg.content_type == SegmentContentType.ENTITY_REF for seg in segments)

    return CapabilityRequirements(
        needs_roles=needs_roles,
        needs_tool_use=bool(content.invocation_context.tool_bindings),
        needs_multimodal=needs_multimodal,
        needs_streaming=content.capability_requirements.needs_streaming,
        needs_json_output=needs_json_output,
        needs_time_based_segmentation=needs_time_based_segmentation,
        needs_entity_anchor=needs_entity_anchor,
    )


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def apply_cost_gate(
    contract: OutputContract | None,
    *,
    threshold: int = DEFAULT_MAX_PASS_COUNT,
) -> None:
    """The cost gate: reject an output contract whose pass count is too high.

    Pass count is a cost multiplier, not a formatting detail — a 12-definition
    contract over a 90-minute video is twelve full analyses of that video.
    """
    if contract is None:
        return
    if contract.pass_count > threshold:
        raise CostGateError(
            f"This prompt requests {contract.pass_count} independent passes over the media, "
            f"above the tenant threshold of {threshold}. Consolidate segment definitions or "
            "raise the threshold explicitly.",
            pass_count=contract.pass_count,
            threshold=threshold,
        )


#: The Templates Service's cross-resource placeholder: ``{{ref:<logical_id>}}``,
#: rebound at import to the runtime id the sibling resource received. Matched
#: loosely (any whitespace, any logical id) so a malformed one is still caught.
_TEMPLATE_REF = re.compile(r"\{\{\s*ref:[^}]*\}\}")


def find_unsubstituted_refs(content: PromptContent) -> list[tuple[str, str]]:
    """Every ``{{ref:…}}`` placeholder left anywhere in the content, with its path.

    Walks the whole content structure rather than a chosen list of fields,
    because the placeholder is legitimate in exactly the fields a template author
    would put it — ``segments[].schemaRef.blockId``, ``outputContract.schemaRef.
    blockId``, a ``mediaUrl``, a tool binding's schema — and a fixed list is how
    the next such field gets missed. Returns ``(json_path, placeholder)`` pairs so
    the report names the location, not just the fact.
    """
    found: list[tuple[str, str]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, str):
            for match in _TEMPLATE_REF.finditer(node):
                found.append((path, match.group(0)))
        elif isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    walk(content.model_dump(mode="json", exclude_none=True), "")
    return found


def collect_awaiting_bindings(content: PromptContent) -> list[dict[str, Any]]:
    """Enumerate bindings that must be resolved before invocation.

    A guardrail is a tenant-local resource, so a portable prompt declares the
    *requirement* and lets the caller resolve it. Baking a tenant-specific
    guardrail id into template content would make the prompt unshareable and
    leave a dangling reference on import.
    """
    awaiting: list[dict[str, Any]] = []
    guardrail = content.invocation_context.guardrail_ref
    if guardrail and guardrail.startswith("$"):
        awaiting.append(
            {
                "binding_type": "guardrail",
                "placeholder": guardrail,
                "required": True,
                "description": "A tenant-local guardrail must be bound before invocation",
            }
        )
    for var in content.template_variables:
        if var.required and var.value is None:
            awaiting.append(
                {
                    "binding_type": "template_variable",
                    "placeholder": var.name,
                    "substitute_into": var.substitute_into,
                    "required": True,
                    "description": var.description
                    or f"Template variable '{var.name}' has no bound value",
                }
            )
    return awaiting


def apply_binding_gate(
    content: PromptContent,
    *,
    binding_types: set[str] | None = None,
) -> None:
    """The binding gate: refuse to proceed with unresolved required bindings.

    ``binding_types`` narrows which bindings are fatal. Publish passes
    ``{"template_variable"}``: a template variable is frozen structure, so an
    unbound one cannot be resolved later. A guardrail, by contrast, is
    tenant-local and *is* resolved later — it is surfaced in ``awaiting_bindings``
    on the compile result rather than blocking publish.
    """
    awaiting = [
        item
        for item in collect_awaiting_bindings(content)
        if binding_types is None or item["binding_type"] in binding_types
    ]
    if awaiting:
        names = ", ".join(str(item["placeholder"]) for item in awaiting)
        raise BindingGateError(
            f"This prompt has unresolved required bindings: {names}", awaiting=awaiting
        )


# ---------------------------------------------------------------------------
# Alias name validation
# ---------------------------------------------------------------------------


def is_reserved_alias(alias: str) -> bool:
    """Whether ``alias`` is a reserved, auto-managed alias name."""
    return alias in _RESERVED_ALIASES
