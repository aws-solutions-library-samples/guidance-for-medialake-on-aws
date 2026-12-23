"""Schema-bound segment definitions — Pegasus fields built from the lane they write.

A Pegasus segment definition used to spell its field shape out inline, and the lane it
wrote declared the same shape again as a Schema Service block — plus a hand-written
mapping between the two in the pipeline. Three copies that nothing kept in step: renaming
a prompt field silently dropped it from the lane.

A **bound** definition names the block instead (``schema_binding``) and supplies only what
the schema cannot know — the model-facing instruction per field and the meaning of each
vocabulary value (``field_guidance``). :func:`expand_bound_definition` joins the two into
the ``fields`` Pegasus receives:

* the field **names** are the block's payload names, so a segment IS a lane row and no
  mapping is needed;
* the **type**, array item type and **vocabulary** come from the block (its member
  tightenings, applied by the Schema Service);
* the **description** is the guidance's instruction (the catalog description is the
  fallback), followed by one ``value = meaning`` sentence per vocabulary value — every
  value the block admits must have a meaning, because an undefined enum value is the
  model's to interpret.

Prompts v3: a definition keeps this mechanism unchanged.

Pure: the caller resolves the block's described fields (``GET …/artifact`` → ``fields``).
"""

from __future__ import annotations

from typing import Any

from domain.errors import SegmentDefinitionError
from domain.models import Definition, FieldGuidance, SchemaBinding

__all__ = [
    "MAX_FIELD_DESCRIPTION_CHARS",
    "derive_segment_json_schema",
    "expand_bound_definition",
    "is_bound",
]

#: TwelveLabs refuses a field description longer than this.
MAX_FIELD_DESCRIPTION_CHARS = 2000

#: Schema field type → Pegasus field type. Anything absent (reference, object, openMap,
#: timerange, timecode, bbox…) has no Pegasus spelling and is refused by name.
_PEGASUS_TYPES: dict[str, str] = {
    "string": "string",
    "text": "string",
    "date": "string",
    "dateTime": "string",
    "enum": "string",
    "number": "number",
    "integer": "integer",
    "boolean": "boolean",
    "array": "array",
}
_PEGASUS_ITEM_TYPES: dict[str, str] = {
    "string": "string",
    "text": "string",
    "number": "number",
    "integer": "integer",
    "boolean": "boolean",
}


def is_bound(definition: Definition) -> bool:
    return definition.schema_binding is not None


def _guidance(value: FieldGuidance | str) -> FieldGuidance:
    return FieldGuidance(description=value) if isinstance(value, str) else value


def _sentence(text: str) -> str:
    text = " ".join(text.split())
    return text if text.endswith((".", "!", "?")) else f"{text}."


def expand_bound_definition(
    definition: Definition,
    *,
    block_id: str,
    major: int,
    block_fields: list[dict[str, Any]],
) -> Definition:
    """The definition with ``fields`` built from the block and the binding pinned.

    Raises:
        SegmentDefinitionError: every problem found, in one message — a guided field the
            block does not declare, a type Pegasus cannot express, a vocabulary value with
            no meaning or a meaning for a value the block does not admit, a value list on
            a field with no vocabulary, a missing or over-long description.
    """
    assert definition.schema_binding is not None
    by_name = {str(f.get("name")): f for f in block_fields}
    binding = definition.schema_binding
    where = f"definition '{definition.id}' ({binding.namespace}@{major})"
    problems: list[str] = []
    fields: dict[str, Any] = {}

    for name, raw in definition.field_guidance.items():
        guidance = _guidance(raw)
        field = by_name.get(name)
        if field is None:
            problems.append(f"'{name}' is not a field of {binding.namespace}@{major}")
            continue
        schema_type = str(field.get("type") or "")
        pegasus_type = _PEGASUS_TYPES.get(schema_type)
        if pegasus_type is None:
            problems.append(f"'{name}' is a {schema_type!r} field, which Pegasus cannot fill")
            continue

        description = guidance.description.strip() or str(field.get("description") or "").strip()
        if not description:
            problems.append(
                f"'{name}' has no instruction: give it field guidance (the block's field "
                "has no description to fall back on)"
            )
            continue

        spec: dict[str, Any] = {"type": pegasus_type}
        vocabulary = field.get("enum") if isinstance(field.get("enum"), list) else None
        if vocabulary is not None:
            unexplained = [v for v in vocabulary if v not in guidance.values]
            unknown = [v for v in guidance.values if v not in vocabulary]
            if unexplained:
                problems.append(f"'{name}' gives no meaning for {unexplained}")
            if unknown:
                problems.append(
                    f"'{name}' explains {unknown}, which {binding.namespace}@{major} does not "
                    "admit — the vocabulary lives on the block"
                )
            spec["enum"] = list(vocabulary)
            description = " ".join(
                [_sentence(description)]
                + [_sentence(f"{v} = {guidance.values.get(v, '')}") for v in vocabulary]
            )
        elif guidance.values:
            problems.append(
                f"'{name}' lists values but {binding.namespace}@{major} gives it no vocabulary; "
                "narrow the block member's enum instead of the prompt's"
            )

        if pegasus_type == "array":
            item_type = _PEGASUS_ITEM_TYPES.get(str(field.get("itemType") or "string"))
            if item_type is None:
                problems.append(
                    f"'{name}' is an array of {field.get('itemType')!r}, which Pegasus cannot fill"
                )
                continue
            spec["items"] = {"type": item_type}

        if len(description) > MAX_FIELD_DESCRIPTION_CHARS:
            problems.append(
                f"'{name}' has a {len(description)}-character description with its value "
                f"meanings; Pegasus accepts at most {MAX_FIELD_DESCRIPTION_CHARS}"
            )
        spec["description"] = description
        fields[name] = spec

    if problems:
        raise SegmentDefinitionError(f"{where}: " + "; ".join(problems))

    return definition.model_copy(
        update={
            "fields": fields,
            "schema_binding": SchemaBinding(
                namespace=binding.namespace, major=major, block_id=block_id
            ),
        }
    )


def derive_segment_json_schema(definitions: list[Definition]) -> dict[str, Any]:
    """The documentary JSON Schema of a segment answer, from the expanded definitions.

    ``{definition: [{start_time, end_time, metadata: {fields…}}]}`` — the shape the
    authors of unbound prompts wrote by hand beside their definitions.
    """
    properties: dict[str, Any] = {}
    for definition in definitions:
        metadata = {
            name: {k: v for k, v in spec.items() if k in ("type", "enum", "items")}
            for name, spec in definition.fields.items()
        }
        properties[definition.id] = {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["start_time", "end_time", "metadata"],
                "properties": {
                    "start_time": {"type": "number"},
                    "end_time": {"type": "number"},
                    "metadata": {"type": "object", "properties": metadata},
                },
            },
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": properties,
    }
