"""Timecoded segments from a transcript: the rules, generated from the definitions.

A segmentation prompt describes one or more TIMELINES (stories, the interviews inside
them, the speaker turns inside those) through its segment definitions. Two things decide
how the model is asked for them, and both are data on the prompt rather than prose an
author has to get right:

* ``time_source`` — where the times come from. ``video_model``: the model watches the
  media and reports times itself (TwelveLabs Pegasus; the definitions ARE the request).
  ``transcript_cues``: a text model reads a timed transcript, and every boundary must be
  one of the transcript's own cue times — a text model that invents a timestamp puts a
  marker where nothing was said.
* ``coverage`` per definition — ``partition`` (the segments tile the whole transcript, no
  gaps, no overlaps) or ``sparse`` (only the spans that match; gaps are the norm).

Under ``transcript_cues`` this module renders the instruction block the model reads
(:func:`render_timelines`) and the JSON Schema the answer is held to
(:func:`derive_transcript_json_schema`), both from the SAME expanded definitions — so the
rules, the field list and the schema cannot drift apart, and no author writes "never
invent timestamps" by hand again.

Pure: no I/O. Bound definitions are expanded (``segment_binding``) before they get here.
"""

from __future__ import annotations

from typing import Any

from domain.models import Definition, PromptContent, PromptType

__all__ = [
    "COVERAGE_PARTITION",
    "COVERAGE_SPARSE",
    "TIME_SOURCE_TRANSCRIPT",
    "TIME_SOURCE_VIDEO",
    "VIDEO_PARTITION_RULE",
    "apply_video_coverage",
    "derive_transcript_json_schema",
    "is_transcript_contract",
    "render_timelines",
]

TIME_SOURCE_VIDEO = "video_model"
TIME_SOURCE_TRANSCRIPT = "transcript_cues"
COVERAGE_PARTITION = "partition"
COVERAGE_SPARSE = "sparse"

_TIME_RULES = (
    "Time rules (every timeline):",
    "- Every start_time is copied exactly from the start_time of a cue in the transcript, "
    "and every end_time exactly from the end_time of a cue. Never invent, round, shift or "
    "interpolate a time: a boundary that is not a cue time is wrong.",
    "- A segment runs from the start_time of its first cue to the end_time of its last cue.",
    "- Within one timeline, segments are listed in time order and never overlap.",
    "- Different timelines are independent: a span may appear in several of them.",
)

_COVERAGE_RULES = {
    COVERAGE_PARTITION: (
        "Coverage: partition. Together these segments cover the whole transcript, from the "
        "first cue's start_time to the last cue's end_time, with no gaps: each segment "
        "starts at the cue right after the previous segment's last cue, so every cue "
        "belongs to exactly one segment."
    ),
    COVERAGE_SPARSE: (
        "Coverage: sparse. Only the spans that match this definition; everything else is "
        "left out, so gaps between segments are expected. An empty list is the correct "
        "answer when nothing in the transcript matches."
    ),
}


#: Appended to a ``partition`` definition's prompt under ``video_model``. Pegasus answers
#: one definition per pass and reads only that definition's prompt, so the rule travels
#: in the prompt itself. A sparse definition adds nothing: that is Pegasus's default.
VIDEO_PARTITION_RULE = (
    "Cover the whole video with consecutive segments, from its first second to its last: "
    "no gaps and no overlaps, each segment starting where the previous one ends."
)


def apply_video_coverage(content: PromptContent) -> PromptContent:
    """The content with each ``partition`` definition's generated rule appended.

    Idempotent — a definition already carrying the rule (a version restored into a
    draft) is left as it is, so the rule never appears twice.
    """
    if content.prompt_type != PromptType.SEGMENTATION or content.time_source != TIME_SOURCE_VIDEO:
        return content
    changed = False
    definitions = []
    for definition in content.definitions:
        if definition.coverage == COVERAGE_PARTITION and VIDEO_PARTITION_RULE not in (
            definition.description or ""
        ):
            description = (definition.description or "").rstrip()
            definition = definition.model_copy(
                update={"description": f"{description} {VIDEO_PARTITION_RULE}".strip()}
            )
            changed = True
        definitions.append(definition)
    return content.model_copy(update={"definitions": definitions}) if changed else content


def is_transcript_contract(content: PromptContent | None) -> bool:
    """Whether ``content`` asks a text model for timelines over transcript cues."""
    return (
        content is not None
        and content.prompt_type == PromptType.SEGMENTATION
        and content.time_source == TIME_SOURCE_TRANSCRIPT
        and bool(content.definitions)
    )


def _field_line(name: str, spec: dict[str, Any]) -> str:
    kind = str(spec.get("type") or "string")
    if kind == "array":
        item = (spec.get("items") or {}).get("type") or "string"
        kind = f"list of {item}"
    vocabulary = spec.get("enum")
    if isinstance(vocabulary, list) and vocabulary:
        kind = f"{kind}, exactly one of: {', '.join(str(v) for v in vocabulary)}"
    description = str(spec.get("description") or "").strip()
    return f"- {name} ({kind}): {description}" if description else f"- {name} ({kind})"


def render_timelines(definitions: list[Definition]) -> str:
    """The model-facing instruction block for ``transcript_cues`` definitions.

    One section per definition — its name, its coverage rule, the author's instruction
    and its fields (with each vocabulary value's meaning, already folded into the field
    description by the binding expansion) — after the shared time rules.
    """
    names = ", ".join(f'"{d.id}"' for d in definitions)
    lines: list[str] = [
        "Timelines",
        "",
        f"Answer with one JSON object whose keys are {names}. Each value is a list of "
        'segments, each {"start_time": "<cue start_time>", "end_time": "<cue end_time>", '
        '"metadata": {…the fields below…}}. Leave a field out of metadata when the '
        "transcript gives no evidence for it; never guess.",
        "",
        *_TIME_RULES,
    ]
    for definition in definitions:
        lines += ["", f"## {definition.id}", _COVERAGE_RULES[definition.coverage]]
        if definition.description.strip():
            lines += ["", definition.description.strip()]
        if definition.fields:
            lines += ["", "Fields (metadata):"]
            lines += [_field_line(name, spec) for name, spec in definition.fields.items()]
    return "\n".join(lines)


def _json_type(spec: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"type": spec.get("type") or "string"}
    if isinstance(spec.get("enum"), list):
        out["enum"] = list(spec["enum"])
    if out["type"] == "array":
        out["items"] = dict(spec.get("items") or {"type": "string"})
    return out


def derive_transcript_json_schema(definitions: list[Definition]) -> dict[str, Any]:
    """The JSON Schema a ``transcript_cues`` answer is held to.

    ``{definition: [{start_time, end_time, metadata: {fields…}}]}`` — the same shape as a
    Pegasus answer, so both methods' results are read by one code path, except that the
    times are the transcript's cue timecodes (strings), not seconds the model measured.
    """
    properties: dict[str, Any] = {}
    for definition in definitions:
        properties[definition.id] = {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["start_time", "end_time", "metadata"],
                "additionalProperties": False,
                "properties": {
                    "start_time": {
                        "type": "string",
                        "description": "A cue's start_time, copied exactly.",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "A cue's end_time, copied exactly.",
                    },
                    "metadata": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            name: _json_type(spec) for name, spec in definition.fields.items()
                        },
                    },
                },
            },
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [d.id for d in definitions],
        "additionalProperties": False,
        "properties": properties,
    }
