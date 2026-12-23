"""Prompt Service v3 domain validation — pure Python, no AWS imports.

Covers the content shape rules, variable detection against declarations
, value validation at render time, the segmentation limits,
the derived ``needs`` and the reference-library feature flags.

Two kinds of outcome, on purpose:

* **Raised** (``ContentValidationError`` and friends): the content cannot be stored
  as declared — a wrong type, a limit, a reserved field. Draft save refuses it.
* **Reported** (``DraftValidation``): findings an author can save work in progress
  with and fix later — an undeclared variable, a construct that contradicts a
  type, a missing output schema. Publish refuses a draft with errors.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from domain.compiler import (
    CompileError,
    count_constructs,
    detect_variables,
    validate_body,
)
from domain.errors import (
    ContentValidationError,
    CostGateError,
    PartialNotAvailableError,
    SegmentDefinitionError,
    SlotValidationError,
    TemplateSyntaxError,
    VariantsNotAvailableError,
)
from domain.models import (
    LATEST_LABEL,
    LIBRARY_VARIABLE_TYPES,
    MEDIA_VARIABLE_TYPES,
    Coverage,
    Definition,
    DetectedVariableInfo,
    DraftValidation,
    FieldType,
    InputModality,
    MediaPurpose,
    Needs,
    Produces,
    PromptContent,
    PromptType,
    TimeSource,
    ValidationIssue,
    Variable,
    VariableType,
)

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

MAX_PROMPTS_PER_TENANT = 1000
MAX_VERSIONS_PER_PROMPT = 1000
MAX_VARIABLES = 50
MAX_MEDIA_VARIABLES = 20
MAX_LABELS = 10
MAX_TAGS = 20
MAX_NAME_LEN = 100
#: A DynamoDB item is capped at 400 KB; 300 KB of content leaves room for
#: the item's keys, audit fields and derived facets.
MAX_CONTENT_BYTES = 300 * 1024

# Segmentation limits.
MAX_DEFINITIONS = 10
MAX_FIELDS_PER_DEFINITION = 20
MAX_ENUM_VALUES_PER_FIELD = 100
MAX_REFERENCE_IMAGES = 4

#: Default pass ceiling — a deploy setting (``MAX_PROMPT_PASS_COUNT``).
DEFAULT_MAX_PASS_COUNT = 10

#: Anthropic models on Bedrock honour at most four cache points.
MAX_CACHE_MARKERS = 4

#: A variable name, or a dotted path declaring the shape of a list item
#: (``shots.frames`` for ``{{#each shots}}{{#each this.frames}}``).
_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)*$")
_DEFINITION_ID_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_-]*$")
_ENTITY_TOKEN_RE = re.compile(r"<@([a-zA-Z_][a-zA-Z0-9_-]*)>")

#: Which feature flag gates each reference-library variable type.
LIBRARY_FLAGS: dict[VariableType, str] = {
    VariableType.VOICE: "voice_library",
    VariableType.CHARACTER: "character_library",
    VariableType.STYLE: "style_library",
}

_MODALITY_BY_TYPE: dict[VariableType, InputModality] = {
    VariableType.IMAGE: InputModality.IMAGE,
    VariableType.VIDEO: InputModality.VIDEO,
    VariableType.AUDIO: InputModality.AUDIO,
    VariableType.FILE: InputModality.FILE,
}

#: Purposes that only make sense on one media type.
_PURPOSE_TYPES: dict[MediaPurpose, frozenset[VariableType]] = {
    MediaPurpose.VOICE: frozenset({VariableType.AUDIO}),
    MediaPurpose.DRIVING_AUDIO: frozenset({VariableType.AUDIO}),
    MediaPurpose.FIRST_FRAME: frozenset({VariableType.IMAGE}),
    MediaPurpose.LAST_FRAME: frozenset({VariableType.IMAGE}),
    MediaPurpose.MASK: frozenset({VariableType.IMAGE}),
    MediaPurpose.CONTROL: frozenset({VariableType.IMAGE, VariableType.VIDEO}),
}


# ---------------------------------------------------------------------------
# Shape (raised)
# ---------------------------------------------------------------------------


def validate_shape(content: PromptContent) -> None:
    """Structural rules the content must satisfy to be stored.

    Raises ``VariantsNotAvailableError``, ``ContentValidationError``
    or ``SegmentDefinitionError`` naming the field.
    """
    if content.variants is not None:
        raise VariantsNotAvailableError()
    validate_variables(content.variables)
    _validate_content_size(content)

    if content.prompt_type == PromptType.STANDARD:
        if content.definitions:
            raise ContentValidationError(
                "A standard prompt has no definitions", field="definitions"
            )
        if content.instructions:
            raise ContentValidationError(
                "A standard prompt has a body, not instructions", field="instructions"
            )
        if content.produces == Produces.JSON and content.output is None:
            raise ContentValidationError(
                "A prompt that produces json needs an output schema", field="output"
            )
        if content.output is not None:
            if (content.output.schema_ref is None) == (content.output.json_schema is None):
                raise ContentValidationError(
                    "output needs exactly one of schema (inline JSON Schema) or a Schema "
                    "block reference",
                    field="output",
                )
            if content.produces != Produces.JSON:
                raise ContentValidationError(
                    "An output schema needs produces: json", field="produces"
                )
    else:
        if content.body:
            raise ContentValidationError(
                "A segmentation prompt has instructions, not a body", field="body"
            )
        if content.output is not None:
            raise ContentValidationError(
                "A segmentation prompt's output is its definitions", field="output"
            )
        if content.time_source == TimeSource.VIDEO_MODEL and content.instructions:
            raise ContentValidationError(
                "A video_model segmentation prompt has no instructions body: Pegasus "
                "rejects free text in segmentation mode",
                field="instructions",
            )
        if content.segment_duration is not None:
            lo, hi = content.segment_duration.min, content.segment_duration.max
            if lo is not None and lo < 0:
                raise ContentValidationError(
                    "segmentDuration.min must be >= 0", field="segmentDuration"
                )
            if lo is not None and hi is not None and hi < lo:
                raise ContentValidationError(
                    "segmentDuration.max must be >= min", field="segmentDuration"
                )
        validate_definitions(content.definitions, content.variables)


def validate_variables(variables: list[Variable]) -> None:
    """Declaration rules."""
    if len(variables) > MAX_VARIABLES:
        raise ContentValidationError(
            f"At most {MAX_VARIABLES} variables are supported (got {len(variables)})",
            field="variables",
        )
    media = [v for v in variables if v.is_media]
    if len(media) > MAX_MEDIA_VARIABLES:
        raise ContentValidationError(
            f"At most {MAX_MEDIA_VARIABLES} media variables are supported (got {len(media)})",
            field="variables",
        )
    seen: set[str] = set()
    for var in variables:
        where = f"variables.{var.name}"
        if not _NAME_RE.match(var.name):
            raise ContentValidationError(
                f"Variable name '{var.name}' must be an identifier", field=where
            )
        if var.name in seen:
            raise ContentValidationError(f"Duplicate variable '{var.name}'", field=where)
        seen.add(var.name)
        if var.is_media:
            assert var.count is not None and var.purpose is not None
            if var.count.min < 0 or var.count.max < 1 or var.count.max < var.count.min:
                raise ContentValidationError(
                    f"Variable '{var.name}' count must satisfy 0 <= min <= max and max >= 1",
                    field=f"{where}.count",
                )
            if var.strength is not None and not 0 <= var.strength <= 1:
                raise ContentValidationError(
                    f"Variable '{var.name}' strength must be between 0 and 1",
                    field=f"{where}.strength",
                )
            allowed = _PURPOSE_TYPES.get(var.purpose)
            if allowed is not None and var.type not in allowed:
                raise ContentValidationError(
                    f"Variable '{var.name}' purpose '{var.purpose.value}' needs a "
                    f"{' or '.join(sorted(t.value for t in allowed))} variable",
                    field=f"{where}.purpose",
                )
            if var.purpose == MediaPurpose.CONTROL and var.control_type is None:
                raise ContentValidationError(
                    f"Variable '{var.name}' with purpose control needs a controlType",
                    field=f"{where}.controlType",
                )
        else:
            for attr in ("purpose", "control_type", "count", "strength", "accepts"):
                if getattr(var, attr) is not None:
                    raise ContentValidationError(
                        f"Variable '{var.name}' is not a media variable and cannot carry {attr}",
                        field=f"{where}.{attr}",
                    )
        if var.window is not None and var.type != VariableType.MESSAGES:
            raise ContentValidationError(
                f"Variable '{var.name}' is not a messages variable and cannot carry window",
                field=f"{where}.window",
            )
        if var.min is not None and var.max is not None and var.max < var.min:
            raise ContentValidationError(
                f"Variable '{var.name}' max must be >= min", field=f"{where}.max"
            )
        if var.max_length is not None and var.max_length < 1:
            raise ContentValidationError(
                f"Variable '{var.name}' maxLength must be >= 1", field=f"{where}.maxLength"
            )


def content_bytes(content: PromptContent) -> int:
    """The stored size of the content, in UTF-8 bytes of its JSON form."""
    payload = content.model_dump(mode="json", include=set(PromptContent.model_fields))
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _validate_content_size(content: PromptContent) -> None:
    size = content_bytes(content)
    if size > MAX_CONTENT_BYTES:
        raise ContentValidationError(
            f"Prompt content is {size} bytes; at most {MAX_CONTENT_BYTES} are supported",
            field="body",
        )


def validate_definitions(definitions: list[Definition], variables: list[Variable]) -> None:
    """Segmentation definition rules."""
    if not definitions:
        raise SegmentDefinitionError("A segmentation prompt needs at least one definition")
    if len(definitions) > MAX_DEFINITIONS:
        raise SegmentDefinitionError(
            f"At most {MAX_DEFINITIONS} definitions are supported (got {len(definitions)})"
        )
    by_name = {v.name: v for v in variables}
    seen: set[str] = set()
    for definition in definitions:
        if not definition.id or not _DEFINITION_ID_RE.match(definition.id):
            raise SegmentDefinitionError(f"Definition id '{definition.id}' must be an identifier")
        if definition.id in seen:
            raise SegmentDefinitionError(f"Duplicate definition '{definition.id}'")
        seen.add(definition.id)
        where = f"definition '{definition.id}'"

        if definition.schema_binding is not None:
            if not definition.schema_binding.namespace.strip():
                raise SegmentDefinitionError(f"{where} binds a schema with no namespace")
            if not definition.field_guidance:
                raise SegmentDefinitionError(
                    f"{where} binds {definition.schema_binding.namespace} but guides no "
                    "field; name the block fields to extract in fieldGuidance"
                )
            fields: dict[str, Any] = {name: {} for name in definition.field_guidance}
        else:
            if definition.field_guidance:
                raise SegmentDefinitionError(
                    f"{where} has fieldGuidance but no schemaBinding; guidance is applied "
                    "to a bound block's fields"
                )
            fields = definition.fields
            if not fields:
                raise SegmentDefinitionError(f"{where} needs fields or a schemaBinding")
            for name, spec in fields.items():
                _validate_field(definition.id, name, spec)
        if len(fields) > MAX_FIELDS_PER_DEFINITION:
            raise SegmentDefinitionError(
                f"{where} declares {len(fields)} fields; at most "
                f"{MAX_FIELDS_PER_DEFINITION} are supported"
            )

        if len(definition.reference_images) > MAX_REFERENCE_IMAGES:
            raise SegmentDefinitionError(
                f"{where} attaches {len(definition.reference_images)} reference images; "
                f"at most {MAX_REFERENCE_IMAGES} are supported"
            )
        for name in definition.reference_images:
            var = by_name.get(name)
            if var is None:
                raise SegmentDefinitionError(
                    f"{where} references image variable '{name}', which is not declared"
                )
            if var.type != VariableType.IMAGE or var.purpose != MediaPurpose.REFERENCE:
                raise SegmentDefinitionError(
                    f"{where}: reference image '{name}' must be an image variable with "
                    "purpose reference"
                )
        for token in _ENTITY_TOKEN_RE.findall(definition.description):
            if token not in definition.reference_images:
                raise SegmentDefinitionError(
                    f"{where} mentions <@{token}> but does not list it in referenceImages"
                )
        for span in definition.time_ranges:
            if not isinstance(span, dict) or "start" not in span or "end" not in span:
                raise SegmentDefinitionError(f"{where}: each time range needs start and end")


def _validate_field(definition_id: str, name: str, spec: Any) -> None:
    where = f"field '{name}' of definition '{definition_id}'"
    if not _NAME_RE.match(name):
        raise SegmentDefinitionError(f"{where}: name must be an identifier")
    if not isinstance(spec, dict):
        raise SegmentDefinitionError(f"{where}: must be an object")
    kind = spec.get("type", "string")
    if kind not in {t.value for t in FieldType}:
        raise SegmentDefinitionError(
            f"{where}: type '{kind}' is not one of {', '.join(t.value for t in FieldType)}"
        )
    if not str(spec.get("description") or "").strip():
        raise SegmentDefinitionError(f"{where}: description is required")
    enum_values = spec.get("enum")
    if enum_values is not None:
        if not isinstance(enum_values, list) or not enum_values:
            raise SegmentDefinitionError(f"{where}: enum must be a non-empty list")
        if len(enum_values) > MAX_ENUM_VALUES_PER_FIELD:
            raise SegmentDefinitionError(
                f"{where}: {len(enum_values)} enum values; at most "
                f"{MAX_ENUM_VALUES_PER_FIELD} are supported"
            )
    if kind == FieldType.ARRAY.value and "items" in spec and not isinstance(spec["items"], dict):
        raise SegmentDefinitionError(f"{where}: items must be an object")


# ---------------------------------------------------------------------------
# Reported validation (draft save, validate, publish)
# ---------------------------------------------------------------------------

FlagReader = Callable[[str], bool]


def validate_content(
    content: PromptContent,
    *,
    flag_enabled: FlagReader | None = None,
) -> DraftValidation:
    """Report every finding at once, so an author sees them together.

    ``flag_enabled`` answers whether a reference-library flag is on; when
    not given the libraries are treated as off.
    """
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    declared = {v.name: v.type.value for v in content.variables}
    field_name = "instructions" if content.prompt_type == PromptType.SEGMENTATION else "body"

    body_result = validate_body(content.text_source, declared, field_name=field_name)
    errors += [_issue("PROMPTS-006", e) for e in body_result.errors]
    warnings += [_issue("PROMPTS-006", w) for w in body_result.warnings]

    detected = _detected_info(content.text_source, declared)

    if body_result.valid:
        counts = count_constructs(content.text_source)
        if counts["output_schema"] > 1:
            errors.append(
                ValidationIssue(
                    code="PROMPTS-032",
                    message="{{outputSchema}} may appear at most once",
                    field=field_name,
                )
            )
        if counts["cache"] > MAX_CACHE_MARKERS:
            warnings.append(
                ValidationIssue(
                    code="PROMPTS-032",
                    message=(
                        f"{counts['cache']} {{{{cache}}}} markers; models honour at most "
                        f"{MAX_CACHE_MARKERS}, so only the first {MAX_CACHE_MARKERS} are used"
                    ),
                    field=field_name,
                )
            )
        if (
            counts["output_schema"]
            and content.prompt_type == PromptType.STANDARD
            and content.output is None
        ):
            errors.append(
                ValidationIssue(
                    code="PROMPTS-032",
                    message="{{outputSchema}} needs an output schema on the prompt",
                    field="output",
                )
            )
        if counts["role"] and content.prompt_type == PromptType.SEGMENTATION:
            pass  # roles are allowed in a transcript instructions body

    for var in content.variables:
        if var.is_library:
            flag = LIBRARY_FLAGS[var.type]
            if flag_enabled is None or not flag_enabled(flag):
                errors.append(
                    ValidationIssue(
                        code="PROMPTS-032",
                        message=(
                            f"Variable '{var.name}' is a {var.type.value} reference, and the "
                            f"{var.type.value} library is not enabled for this tenant"
                        ),
                        field=f"variables.{var.name}",
                    )
                )

    for definition in content.definitions:
        try:
            desc = validate_body(definition.description, declared, field_name="description")
        except Exception as exc:  # pragma: no cover - validate_body reports, never raises
            desc = None
            errors.append(
                ValidationIssue(code="PROMPTS-006", message=str(exc), definition_id=definition.id)
            )
        if desc is not None:
            for e in desc.errors:
                issue = _issue("PROMPTS-006", e)
                issue.definition_id = definition.id
                errors.append(issue)

    return DraftValidation(
        valid=not errors, errors=errors, warnings=warnings, detected_variables=detected
    )


def _issue(code: str, error: CompileError) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=error.message,
        field=error.field,
        line=error.line or None,
        column=error.column or None,
    )


def _detected_info(template: str, declared: dict[str, str]) -> list[DetectedVariableInfo]:
    try:
        found = detect_variables(template)
    except (TemplateSyntaxError, PartialNotAvailableError):
        return []
    return [
        DetectedVariableInfo(
            name=name,
            usages=sorted(var.usages),
            nested={k: sorted(v) for k, v in sorted(var.nested.items())},
            declared=name in declared,
        )
        for name, var in sorted(found.items())
    ]


def suggested_type(usages: set[str], nested: dict[str, set[str]]) -> VariableType:
    """The type the editor should pre-fill for a detected, undeclared variable."""
    if "media" in usages:
        return VariableType.IMAGE
    if "voice" in usages:
        return VariableType.VOICE
    if "list" in usages or nested:
        return VariableType.LIST
    return VariableType.TEXT


# ---------------------------------------------------------------------------
# Render-time values
# ---------------------------------------------------------------------------


def validate_and_merge_values(
    variables: list[Variable],
    provided: dict[str, Any],
) -> dict[str, Any]:
    """Validate the caller's values, apply defaults, return the merged map.

    Raises :class:`SlotValidationError` (PROMPTS-007) on a missing required value
    or a constraint violation. Media values are checked for shape only (asset ref
    or URL); resolving them is the Models service's job.
    """
    values: dict[str, Any] = {}
    for var in variables:
        if "." in var.name:
            # A nested item declaration: its values arrive inside the parent list.
            continue
        value = provided.get(var.name)
        if value is None:
            if var.required and var.default is None:
                raise SlotValidationError(
                    f"Required variable '{var.name}' was not provided", field=var.name
                )
            value = var.default
        if value is not None:
            _validate_value(var, value)
        values[var.name] = value
    return values


def _is_media_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value)
    return isinstance(value, dict) and ("assetId" in value or "asset_id" in value or "url" in value)


def _is_library_value(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value)
    return isinstance(value, dict) and (
        "collectionId" in value or "collection_id" in value or "resourceId" in value
    )


def _validate_value(var: Variable, value: Any) -> None:
    name = var.name
    t = var.type
    if t == VariableType.TEXT:
        if not isinstance(value, str):
            raise SlotValidationError(f"Variable '{name}' must be text", field=name)
        if var.allowed_values is not None and value not in var.allowed_values:
            raise SlotValidationError(
                f"Variable '{name}' must be one of {var.allowed_values}", field=name
            )
        if var.max_length is not None and len(value) > var.max_length:
            raise SlotValidationError(
                f"Variable '{name}' must be at most {var.max_length} characters", field=name
            )
    elif t == VariableType.NUMBER:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SlotValidationError(f"Variable '{name}' must be a number", field=name)
        if var.min is not None and value < var.min:
            raise SlotValidationError(f"Variable '{name}' must be >= {var.min}", field=name)
        if var.max is not None and value > var.max:
            raise SlotValidationError(f"Variable '{name}' must be <= {var.max}", field=name)
        if var.allowed_values is not None and value not in var.allowed_values:
            raise SlotValidationError(
                f"Variable '{name}' must be one of {var.allowed_values}", field=name
            )
    elif t == VariableType.BOOLEAN:
        if not isinstance(value, bool):
            raise SlotValidationError(f"Variable '{name}' must be a boolean", field=name)
    elif t in (VariableType.LIST, VariableType.MESSAGES):
        if not isinstance(value, list):
            raise SlotValidationError(f"Variable '{name}' must be a list", field=name)
        if var.min is not None and len(value) < var.min:
            raise SlotValidationError(
                f"Variable '{name}' must have at least {int(var.min)} items", field=name
            )
        if var.max is not None and len(value) > var.max:
            raise SlotValidationError(
                f"Variable '{name}' must have at most {int(var.max)} items", field=name
            )
        if t == VariableType.MESSAGES:
            for i, turn in enumerate(value):
                if not isinstance(turn, dict) or turn.get("role") not in (
                    "system",
                    "user",
                    "assistant",
                    "tool",
                ):
                    raise SlotValidationError(
                        f"Variable '{name}' turn {i} needs a role of system, user, "
                        "assistant or tool",
                        field=name,
                    )
    elif t == VariableType.OBJECT:
        if not isinstance(value, dict):
            raise SlotValidationError(f"Variable '{name}' must be an object", field=name)
    elif t in MEDIA_VARIABLE_TYPES:
        assert var.count is not None
        items = value if isinstance(value, list) else [value]
        if not all(_is_media_value(v) for v in items):
            raise SlotValidationError(
                f"Variable '{name}' must be an asset reference ({{assetId}}) or a URL",
                field=name,
            )
        if len(items) < var.count.min or len(items) > var.count.max:
            raise SlotValidationError(
                f"Variable '{name}' takes {var.count.min}..{var.count.max} items "
                f"(got {len(items)})",
                field=name,
            )
    elif t in LIBRARY_VARIABLE_TYPES and not _is_library_value(value):
        raise SlotValidationError(
            f"Variable '{name}' must be a reference library entry ({{collectionId}}) or a "
            "provider resource id",
            field=name,
        )


# ---------------------------------------------------------------------------
# Derived facets — never authored
# ---------------------------------------------------------------------------


def derive_needs(content: PromptContent) -> Needs:
    """What the prompt needs from a model, from its content alone."""
    modalities: list[InputModality] = []
    by_purpose: dict[str, int] = {}
    libraries: list[str] = []

    text_inputs = any(
        v.type
        in (
            VariableType.TEXT,
            VariableType.NUMBER,
            VariableType.BOOLEAN,
            VariableType.LIST,
            VariableType.OBJECT,
            VariableType.MESSAGES,
        )
        for v in content.variables
    )
    if content.text_source.strip() or text_inputs:
        modalities.append(InputModality.TEXT)
    for var in content.variables:
        if var.is_media:
            assert var.purpose is not None and var.count is not None
            modality = _MODALITY_BY_TYPE[var.type]
            if modality not in modalities:
                modalities.append(modality)
            by_purpose[var.purpose.value] = by_purpose.get(var.purpose.value, 0) + var.count.max
        elif var.is_library and var.type.value not in libraries:
            libraries.append(var.type.value)

    roles = False
    inline_refs = False
    try:
        roles = count_constructs(content.text_source)["role"] > 0
        found = detect_variables(content.text_source)
        inline_refs = any(
            "media" in v.usages
            or "voice" in v.usages
            or any("media" in u for u in v.nested.values())
            for v in found.values()
        )
    except (TemplateSyntaxError, PartialNotAvailableError):
        pass
    if any(d.reference_images for d in content.definitions):
        inline_refs = True
        if InputModality.IMAGE not in modalities:
            modalities.append(InputModality.IMAGE)

    is_segmentation = content.prompt_type == PromptType.SEGMENTATION
    if (
        is_segmentation
        and content.time_source == TimeSource.VIDEO_MODEL
        and InputModality.VIDEO not in modalities
    ):
        modalities.append(InputModality.VIDEO)

    return Needs(
        input_modalities=modalities,
        media_by_purpose=by_purpose,
        inline_references=inline_refs,
        json_output=(content.produces == Produces.JSON) or is_segmentation,
        roles=roles,
        segmentation=is_segmentation,
        pass_count=len(content.definitions) if is_segmentation else 0,
        library_kinds=libraries,
    )


def apply_cost_gate(content: PromptContent, *, threshold: int) -> None:
    """Refuse a segmentation prompt above the pass ceiling."""
    passes = len(content.definitions)
    if content.prompt_type == PromptType.SEGMENTATION and passes > threshold:
        raise CostGateError(
            f"The prompt's {passes} definitions are each a full pass over the media; the "
            f"ceiling is {threshold}",
            pass_count=passes,
            threshold=threshold,
        )


def find_unsubstituted_refs(content: PromptContent) -> list[tuple[str, str]]:
    """``{{ref:…}}`` Templates placeholders left behind by an import (PROMPTS-025)."""
    found: list[tuple[str, str]] = []
    pattern = re.compile(r"\{\{\s*ref:[^}]*\}\}")
    if content.output is not None and content.output.schema_ref is not None:
        block_id = content.output.schema_ref.block_id
        if pattern.search(block_id):
            found.append(("output.schema.blockId", block_id))
    for definition in content.definitions:
        binding = definition.schema_binding
        if binding is not None and binding.block_id and pattern.search(binding.block_id):
            found.append((f"definitions.{definition.id}.schemaBinding.blockId", binding.block_id))
    return found


def is_reserved_label(label: str) -> bool:
    return label == LATEST_LABEL


def validate_label_name(label: str) -> None:
    if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", label):
        raise ContentValidationError(
            f"Label '{label}' must be 1-32 lowercase letters, digits, '-' or '_', starting "
            "with a letter",
            field="label",
        )


def partition_coverage(definition: Definition) -> bool:
    return definition.coverage == Coverage.PARTITION
