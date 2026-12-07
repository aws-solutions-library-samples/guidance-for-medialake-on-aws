"""Render prompt content into the provider-agnostic intermediate representation.

This module is the boundary the whole v2 design rests on: it turns
segments plus slot values into an IR of role-tagged messages and typed parts, and
it knows nothing about Bedrock, Fireworks, fal.ai, or TwelveLabs. If a provider
field name ever appears here, the separation has leaked and the Models Service
has lost its ability to retarget a prompt.

Render sequence:

1. validate slot values, apply defaults, PII policy, and length bounds
2. resolve each segment's conditional
3. apply the history policy
4. render each surviving segment body
5. emit IR messages, coalescing adjacent same-role segments

Pure Python, no AWS imports.

"""

from __future__ import annotations

import json
from typing import Any

from domain.compiler import (
    RenderBudget,
    estimate_tokens,
    evaluate_conditional,
    render_segment_body,
)
from domain.models import (
    EntityRef,
    HistoryPolicyKind,
    IntermediateRepresentation,
    IrMessage,
    IrPart,
    OutputContract,
    PromptContent,
    SchemaRenderAs,
    Segment,
    SegmentContentType,
    SegmentRole,
    Slot,
    SlotSourceBinding,
)
from domain.segmentation import is_transcript_contract, render_timelines
from domain.validation import validate_and_merge_slots

# History turns are IR messages supplied by the caller, not prompt content.
HistoryTurn = dict[str, Any]

_MEDIA_PART_TYPES = {
    SegmentContentType.IMAGE_REF,
    SegmentContentType.VIDEO_REF,
    SegmentContentType.AUDIO_REF,
    SegmentContentType.FILE_REF,
}


class RenderOutcome:
    """The result of rendering prompt content into IR."""

    def __init__(
        self,
        ir: IntermediateRepresentation,
        redacted_slots: list[str],
        included_segment_ids: list[str],
        skipped_segment_ids: list[str],
    ) -> None:
        self.ir = ir
        self.redacted_slots = redacted_slots
        self.included_segment_ids = included_segment_ids
        self.skipped_segment_ids = skipped_segment_ids


def render(
    content: PromptContent,
    *,
    slot_values: dict[str, Any] | None = None,
    history: list[HistoryTurn] | None = None,
    resolved_schemas: dict[str, dict[str, Any]] | None = None,
) -> RenderOutcome:
    """Render ``content`` into the provider-agnostic IR.

    ``resolved_schemas`` maps ``"{block_id}/{major}"`` to a
    compiled JSON Schema, supplied by the service layer for any ``schema_ref``
    segment. The renderer never fetches: it is pure, so the same content plus the
    same inputs always yields the same IR.
    """
    values, redacted = validate_and_merge_slots(content.slots, slot_values or {})
    values = _augment_static_values(content.slots, values)

    ordered = content.ordered_segments()
    included: list[Segment] = []
    skipped: list[str] = []
    for seg in ordered:
        if evaluate_conditional(seg.conditional, values):
            included.append(seg)
        else:
            skipped.append(seg.segment_id)

    messages: list[IrMessage] = []
    anchors: list[EntityRef] = []

    history_messages = _apply_history_policy(content, history or [])

    # One budget for the whole prompt: the compile response carries every segment
    # together, so that is the unit the size bound has to cover.
    budget = RenderBudget()
    for seg in included:
        parts = _segment_to_parts(
            seg, values, resolved_schemas or {}, content.output_contract, budget
        )
        if not parts:
            continue
        for part in parts:
            if part.entity_name:
                anchor = next(
                    (ref for ref in seg.entity_refs if ref.name == part.entity_name), None
                )
                if anchor is not None and all(a.name != anchor.name for a in anchors):
                    anchors.append(anchor)
        _append_parts(messages, seg.role, parts)

    # A transcript-cues contract's timelines are part of the request, not decoration:
    # without them the model does not know what to return or that times must be cue
    # times. An author places them with an output_contract segment; absent one, they
    # close the last user turn.
    if is_transcript_contract(content.output_contract) and not any(
        seg.content_type == SegmentContentType.OUTPUT_CONTRACT for seg in included
    ):
        _append_parts(
            messages,
            SegmentRole.USER,
            [
                IrPart(
                    type=SegmentContentType.TEXT,
                    text=render_timelines(content.output_contract),  # type: ignore[arg-type]
                )
            ],
        )

    # History sits after any leading system segments and before the remaining
    # turns, matching how a chat destination expects prior context to appear.
    if history_messages:
        insert_at = 0
        while insert_at < len(messages) and messages[insert_at].role == SegmentRole.SYSTEM:
            insert_at += 1
        messages[insert_at:insert_at] = history_messages

    ir = IntermediateRepresentation(
        messages=messages,
        entity_anchors=anchors,
        estimated_tokens=_estimate_ir_tokens(messages),
    )
    return RenderOutcome(ir, redacted, [seg.segment_id for seg in included], skipped)


def _augment_static_values(slots: list[Slot], values: dict[str, Any]) -> dict[str, Any]:
    """Ensure static slots always carry their declared value."""
    augmented = dict(values)
    for slot in slots:
        if slot.source_binding == SlotSourceBinding.STATIC:
            augmented[slot.name] = slot.default
    return augmented


def _segment_to_parts(
    seg: Segment,
    values: dict[str, Any],
    resolved_schemas: dict[str, dict[str, Any]],
    output_contract: OutputContract | None = None,
    budget: RenderBudget | None = None,
) -> list[IrPart]:
    """Convert one segment into IR parts."""
    budget = budget or RenderBudget()
    if seg.content_type == SegmentContentType.TEXT:
        text = render_segment_body(seg.template_body, values, budget)
        if not text.strip():
            return []
        return [IrPart(type=SegmentContentType.TEXT, text=text, cacheable=seg.cacheable)]

    if seg.content_type in _MEDIA_PART_TYPES:
        # ``media_url`` is a template like the body, not a literal. Both shipped
        # authoring conventions must produce the same part — ``"mediaUrl":
        # "{{image_url}}"`` and ``"templateBody": "{{image_url}}"`` — because
        # nothing downstream substitutes: the Models Service translates the IR
        # verbatim. Before this the first form put the literal string
        # ``{{image_url}}`` on the wire as the image URL, so the review prompt's
        # frame never reached the model while its text-only siblings rendered.
        url = (
            render_segment_body(seg.media_url, values, budget).strip()
            or render_segment_body(seg.template_body, values, budget).strip()
        )
        if not url:
            return []
        return [
            IrPart(
                type=seg.content_type,
                media_url=url,
                media_type=_media_type_for(seg.content_type),
                cacheable=seg.cacheable,
            )
        ]

    if seg.content_type == SegmentContentType.JSON_SCHEMA:
        return [
            IrPart(
                type=SegmentContentType.JSON_SCHEMA,
                json_schema=seg.json_schema,
                cacheable=seg.cacheable,
            )
        ]

    if seg.content_type == SegmentContentType.SCHEMA_REF:
        return _schema_ref_parts(seg, values, resolved_schemas, budget)

    if seg.content_type == SegmentContentType.OUTPUT_CONTRACT:
        return _output_contract_parts(seg, values, resolved_schemas, output_contract, budget)

    if seg.content_type == SegmentContentType.ENTITY_REF:
        return _entity_ref_parts(seg, values, budget)

    return []


def _media_type_for(content_type: SegmentContentType) -> str:
    """The coarse media class of a media segment (not a MIME type).

    Deliberately coarse: the concrete MIME type depends on the asset and the
    destination's accepted formats, both of which the Models Service resolves.
    """
    return {
        SegmentContentType.IMAGE_REF: "image",
        SegmentContentType.VIDEO_REF: "video",
        SegmentContentType.AUDIO_REF: "audio",
        SegmentContentType.FILE_REF: "file",
    }[content_type]


def _schema_ref_parts(
    seg: Segment,
    values: dict[str, Any],
    resolved_schemas: dict[str, dict[str, Any]],
    budget: RenderBudget,
) -> list[IrPart]:
    """Render a schema *into* the prompt (reference-in-prompt).

    This is not the output contract: the schema becomes text the model reads.
    """
    ref = seg.schema_ref
    if ref is None:
        return []
    key = f"{ref.block_id}/{ref.major}"
    schema = resolved_schemas.get(key)
    prefix = render_segment_body(seg.template_body, values, budget)

    if schema is None:
        # Fail open with just the author's prose rather than emitting a broken
        # schema block. The service layer decides whether an unresolved schema is
        # fatal; the renderer stays pure.
        return (
            [IrPart(type=SegmentContentType.TEXT, text=prefix, cacheable=seg.cacheable)]
            if prefix.strip()
            else []
        )

    if seg.render_as == SchemaRenderAs.NATURAL_LANGUAGE_SUMMARY:
        rendered = _schema_to_prose(schema)
    elif seg.render_as == SchemaRenderAs.EXAMPLE_INSTANCE:
        rendered = json.dumps(_schema_to_example(schema), indent=2, sort_keys=True)
    else:
        rendered = json.dumps(schema, indent=2, sort_keys=True)

    text = f"{prefix}\n{rendered}".strip() if prefix.strip() else rendered
    return [IrPart(type=SegmentContentType.TEXT, text=text, cacheable=seg.cacheable)]


def _output_contract_parts(
    seg: Segment,
    values: dict[str, Any],
    resolved_schemas: dict[str, dict[str, Any]],
    contract: OutputContract | None,
    budget: RenderBudget,
) -> list[IrPart]:
    """Render the prompt's OWN output contract into the prompt (one source of truth).

    The contract is what the Models Service enforces the response against; this
    puts the same shape in front of the model as instruction text, in the form
    ``render_as`` asks for. An inline ``json_schema`` is rendered directly; a
    ``schema_ref`` contract uses the resolved schema the service layer supplied.
    With no renderable schema only the prose prefix is emitted — publish already
    refuses that shape (``validate_output_contract_segments``), so at render time
    it can only mean an unresolved ``schema_ref``, and the renderer stays pure.
    """
    prefix = render_segment_body(seg.template_body, values, budget)
    if contract is not None and is_transcript_contract(contract):
        rendered = render_timelines(contract)
        text = f"{prefix}\n\n{rendered}".strip() if prefix.strip() else rendered
        return [IrPart(type=SegmentContentType.TEXT, text=text, cacheable=seg.cacheable)]
    schema: dict[str, Any] | None = None
    if contract is not None:
        if contract.json_schema:
            schema = contract.json_schema
        elif contract.schema_ref is not None:
            schema = resolved_schemas.get(
                f"{contract.schema_ref.block_id}/{contract.schema_ref.major}"
            )
    if schema is None:
        return (
            [IrPart(type=SegmentContentType.TEXT, text=prefix, cacheable=seg.cacheable)]
            if prefix.strip()
            else []
        )
    if seg.render_as == SchemaRenderAs.NATURAL_LANGUAGE_SUMMARY:
        rendered = _schema_to_prose(schema)
    elif seg.render_as == SchemaRenderAs.EXAMPLE_INSTANCE:
        rendered = json.dumps(_schema_to_example(schema), indent=2, sort_keys=True)
    else:
        rendered = json.dumps(schema, indent=2, sort_keys=True)
    text = f"{prefix}\n{rendered}".strip() if prefix.strip() else rendered
    return [IrPart(type=SegmentContentType.TEXT, text=text, cacheable=seg.cacheable)]


def _entity_ref_parts(seg: Segment, values: dict[str, Any], budget: RenderBudget) -> list[IrPart]:
    """Emit entity-anchor parts plus the surrounding prose.

    Each anchor becomes its own part carrying the entity name and media URL, and
    the body text is emitted alongside so the ``<@name>`` mentions in the prose
    keep their context. Several anchors in one segment express co-presence.
    """
    parts: list[IrPart] = []
    for ref in seg.entity_refs:
        parts.append(
            IrPart(
                type=SegmentContentType.ENTITY_REF,
                entity_name=ref.name,
                media_url=ref.media_url or None,
                media_type=ref.media_type.value,
                text=ref.description or None,
                cacheable=seg.cacheable,
            )
        )
    body = render_segment_body(seg.template_body, values, budget)
    if body.strip():
        parts.append(IrPart(type=SegmentContentType.TEXT, text=body, cacheable=seg.cacheable))
    return parts


def _append_parts(messages: list[IrMessage], role: SegmentRole, parts: list[IrPart]) -> None:
    """Append parts, coalescing into the previous message when the role matches.

    Coalescing matters: destinations reject consecutive same-role turns, and
    authoring three text segments in a row is normal.
    """
    if messages and messages[-1].role == role:
        messages[-1].parts.extend(parts)
    else:
        messages.append(IrMessage(role=role, parts=parts))


def _apply_history_policy(content: PromptContent, history: list[HistoryTurn]) -> list[IrMessage]:
    """Fold prior turns in according to the prompt's history policy."""
    policy = content.invocation_context.history_policy
    if policy.kind == HistoryPolicyKind.NONE or not history:
        return []

    turns = history
    if policy.kind == HistoryPolicyKind.WINDOWED:
        window = policy.window or 0
        turns = history[-window:] if window > 0 else []
    elif policy.kind == HistoryPolicyKind.SUMMARIZED:
        # Summarization needs a model call, which the Prompt Service must not
        # make — it would turn a pure render into an inference and put the Prompt
        # Service on the invocation hot path. The caller supplies an already
        # summarized turn; absent that, the full history is passed through.
        summary = next((turn for turn in history if turn.get("role") == "summary"), None)
        if summary is not None:
            return [
                IrMessage(
                    role=SegmentRole.USER,
                    parts=[IrPart(type=SegmentContentType.TEXT, text=str(summary.get("text", "")))],
                )
            ]

    return [_history_turn_to_message(turn) for turn in turns if _history_turn_to_message(turn)]


def _history_turn_to_message(turn: HistoryTurn) -> IrMessage | None:
    """Coerce one caller-supplied history turn into an IR message."""
    raw_role = str(turn.get("role", "user"))
    try:
        role = SegmentRole(raw_role)
    except ValueError:
        role = SegmentRole.USER
    text = turn.get("text") or turn.get("content")
    if not isinstance(text, str) or not text.strip():
        return None
    return IrMessage(role=role, parts=[IrPart(type=SegmentContentType.TEXT, text=text)])


def _estimate_ir_tokens(messages: list[IrMessage]) -> int:
    """Heuristic token estimate across all text parts of the IR."""
    total = 0
    for message in messages:
        for part in message.parts:
            if part.text:
                total += estimate_tokens(part.text)
            if part.json_schema:
                total += estimate_tokens(json.dumps(part.json_schema))
    return total


# ---------------------------------------------------------------------------
# Schema rendering helpers (reference-in-prompt)
# ---------------------------------------------------------------------------


def _schema_to_prose(schema: dict[str, Any], *, indent: int = 0) -> str:
    """Describe a JSON Schema in prose.

    Some destinations follow a plain-language description of the desired shape
    far more reliably than a raw JSON Schema block, so this is a first-class
    render mode rather than a fallback.
    """
    lines: list[str] = []
    pad = "  " * indent
    properties = schema.get("properties")
    required = set(schema.get("required", []) or [])

    if not isinstance(properties, dict):
        declared = schema.get("type", "value")
        description = schema.get("description")
        return f"{pad}A {declared}" + (f" — {description}" if description else "")

    for name, spec in properties.items():
        if not isinstance(spec, dict):
            continue
        declared = spec.get("type", "string")
        marker = "required" if name in required else "optional"
        description = spec.get("description", "")
        enum_values = spec.get("enum")
        line = f"{pad}- {name} ({declared}, {marker})"
        if description:
            line += f": {description}"
        if isinstance(enum_values, list) and enum_values:
            line += f" One of: {', '.join(str(v) for v in enum_values)}."
        lines.append(line)
        if declared == "object" and isinstance(spec.get("properties"), dict):
            lines.append(_schema_to_prose(spec, indent=indent + 1))
        elif declared == "array" and isinstance(spec.get("items"), dict):
            items = spec["items"]
            if isinstance(items.get("properties"), dict):
                lines.append(f"{pad}  Each item has:")
                lines.append(_schema_to_prose(items, indent=indent + 2))
    return "\n".join(lines)


def _schema_to_example(schema: dict[str, Any]) -> Any:
    """Build a minimal example instance that satisfies ``schema``'s shape."""
    if "example" in schema:
        return schema["example"]
    if "const" in schema:
        return schema["const"]
    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        return enum_values[0]

    declared = schema.get("type", "string")
    if declared == "object":
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return {}
        return {
            name: _schema_to_example(spec)
            for name, spec in properties.items()
            if isinstance(spec, dict)
        }
    if declared == "array":
        items = schema.get("items")
        return [_schema_to_example(items)] if isinstance(items, dict) else []
    if declared == "integer":
        return 0
    if declared == "number":
        return 0.0
    if declared == "boolean":
        return True
    if declared == "null":
        return None
    return schema.get("description", "string")
