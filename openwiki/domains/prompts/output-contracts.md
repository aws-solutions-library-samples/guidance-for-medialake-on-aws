---
type: Domain Topic
title: Prompt output contracts
description: How a prompt declares the shape of the answer, including segment definitions, schema bindings, transcript timelines, schema resolution and the cost gate.
status: draft
owners:
- media-platform
sources:
- id: prompts-models
  title: backend/src/prompts/domain/models.py
  resource: ../../../backend/src/prompts/domain/models.py
- id: prompts-validation
  title: backend/src/prompts/domain/validation.py
  resource: ../../../backend/src/prompts/domain/validation.py
- id: prompts-segmentation
  title: backend/src/prompts/domain/segmentation.py
  resource: ../../../backend/src/prompts/domain/segmentation.py
- id: prompts-segment-binding
  title: backend/src/prompts/domain/segment_binding.py
  resource: ../../../backend/src/prompts/domain/segment_binding.py
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-schema-gateway
  title: backend/src/prompts/infra/schema_gateway.py
  resource: ../../../backend/src/prompts/infra/schema_gateway.py
- id: prompts-renderer
  title: backend/src/prompts/domain/renderer.py
  resource: ../../../backend/src/prompts/domain/renderer.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
---

# Prompt output contracts

## Overview

An output contract tells the Models service what shape the model's answer must have. It is part of
the prompt's content, is frozen into each version and is returned unchanged by a compile together
with the resolved schema. The Prompts service validates the contract and resolves the schemas it
names. It does not enforce the contract against a model response, and it does not read the
enforcement fields further. The Models service applies the enforcement mode to the destination it
selects.

A contract has these fields:

| Field | Meaning |
|---|---|
| `schemaRef` | A pinned Schema block (`blockId`) and `major`. |
| `jsonSchema` | An inline JSON Schema. |
| `enforcementMode` | `native_structured_output` (default), `native_tool_schema`, `prompt_instructed`, `post_hoc_validate` or `segment_definition_array`. |
| `onUnsupported` | `reject_destination` (default), `degrade_to_prompt_instruction` or `validate_and_retry`. Stored and returned to the caller. |
| `passCount` | The number of independent full passes the request costs. At least 1. |
| `segmentDefinitions` | The extraction requests of a video-analysis contract. |
| `timeSource` | `video_model` (default) or `transcript_cues`. |

## Rules and behaviour

### Shape

- A contract carries exactly one of `schemaRef` and a non-empty `jsonSchema`. Both together are
  refused, because a pinned schema and an inline copy drift apart.
- Two cases need neither. A `transcript_cues` contract generates its answer schema from its
  definitions. A `segment_definition_array` contract whose every definition is schema-bound derives
  a documentary schema from the blocks it binds.
- A `schemaRef` needs a non-empty `blockId` and a `major` of at least 1. A pinned major is
  immutable, so a published prompt does not change when the schema evolves. Moving to a new major
  is an explicit new version.
- `segmentDefinitions` are valid only with the mode `segment_definition_array`, except under
  `timeSource` `transcript_cues`.
- The service stores `onUnsupported` and returns it with the contract. It does not interpret it.

### Segment definitions

A segment definition is one extraction request for a video model. Each definition is billed by the
destination as an independent full pass over the media.

| Property | Meaning |
|---|---|
| `name` | Required, unique within the contract. |
| `prompt` | The instruction for this definition. |
| `fields` | The field shape the model fills, as a map of field name to a type specification. |
| `timeRanges` | Optional spans of the asset to narrow the definition to. |
| `maxTokens` | Optional, at least 1. |
| `schemaBinding`, `fieldGuidance` | Build `fields` from a Schema block. See schema bindings below. |
| `coverage` | `sparse` (default) or `partition`. |

Publish enforces these rules for the mode `segment_definition_array`:

- The contract has at least one definition and at most 20.
- `passCount` equals the number of definitions.
- A definition has at most 20 fields, and a field has at most 100 enum values.
- No two definitions have the same field shape, meaning the same field names with the same
  declared types, ignoring descriptions and enum members. Such definitions must be merged into one
  definition with a `type` enum, because each one multiplies the cost for no extra information.
- `fieldGuidance` is allowed only together with a `schemaBinding`, and a binding needs a non-empty
  namespace and at least one guided field.

### Cost gate

Publish refuses a contract whose `passCount` is above the threshold with `PROMPTS-022`. The
threshold is the value of `MAX_PROMPT_PASS_COUNT` on the API function, 6 by default. The refusal
reports the pass count and the threshold.

### Schema bindings

A bound definition names the Schema block it extracts into by namespace, which is the same in every
tenant, and supplies only what the schema cannot know: the instruction for each field and the
meaning of each vocabulary value. The service builds `fields` from the block, so a field renamed in
the block follows without a hand-written mapping.

- `major` is optional on a draft. At publish the service pins the newest active major, records its
  block identifier, and freezes the expanded fields in the version. An explicit major that is
  deprecated is refused at publish. A draft compile accepts it.
- The field names are the guided names, and each must be a field of the block. The field type
  comes from the block. The types that can be filled are `string`, `text`, `date`, `dateTime`,
  `enum` (all as a string), `number`, `integer`, `boolean` and `array` of `string`, `text`,
  `number`, `integer` or `boolean`. Any other type is refused by name.
- The description of a field is the guidance text, or the block's description when the guidance
  has none. A field with neither is refused.
- When the block field has a vocabulary, the service copies the values into the field. Every value
  needs a meaning in `values`, and a meaning for a value the block does not admit is refused.
  Values on a field that has no vocabulary are refused. Each meaning is appended to the
  description as `value = meaning`.
- A description, including the appended meanings, is at most 2,000 characters.
- Guidance written as a plain string is the description with no value meanings.
- All problems of one definition are reported together in one `PROMPTS-024` error.
- The service also derives the documentary `jsonSchema` of the contract from the expanded
  definitions, when the contract has neither a `schemaRef` nor a `jsonSchema`.

A bound definition needs the Schema API. Without a configured endpoint the publish or compile is
refused with `PROMPTS-018`.

### Coverage

- Under `video_model`, a `partition` definition gets one sentence appended to its prompt that
  tells the model to cover the whole video with consecutive segments and no gaps or overlaps.
  The append is applied once and is skipped when the sentence is already present. A `sparse`
  definition adds nothing.
- Under `transcript_cues`, the coverage rule is generated into the timeline instructions. A
  `partition` definition covers every cue exactly once. A `sparse` definition lists only the
  matching spans, and an empty list is a correct answer.

### Transcript timelines

A contract with `timeSource` `transcript_cues` asks a text model for timecoded segments over a
transcript that the caller supplies. The model needs no video capability, so the prompt does not
derive `needsTimeBasedSegmentation`.

- The mode must not be `segment_definition_array`, and the contract must not have a `schemaRef`.
- The definitions are validated as above, `passCount` must be 1, and no definition may narrow
  `timeRanges`.
- At compile, the service generates the instruction block from the definitions: how to answer,
  the time rules, and for each definition its name, its coverage rule, its prompt and its fields.
  The time rules require every start time and end time to be copied from a cue of the transcript
  and never invented, rounded or interpolated. Segments within one timeline are in time order and
  do not overlap, and different timelines are independent.
- The block is rendered in place of an `output_contract` segment. When the prompt has none, the
  service appends the block as a text part of the user role, which joins the last message when
  that message is a user turn and otherwise starts a new user message.
- The answer schema is generated from the same definitions on every publish and compile. It is an
  object with one array per definition, whose items have `start_time` and `end_time` strings and a
  `metadata` object with the definition's fields. No additional properties are allowed.

### Schema resolution

The service resolves every schema a prompt pins through the Schema API: `schema_ref` segments, the
contract's `schemaRef` and the `schemaRef` of a tool binding. The request is signed, has a 5-second
timeout and reads the compiled schema of the block major.

- At publish, every pinned schema is resolved, so a version that cannot compile is never created.
  An archived major is refused. A deprecated major is refused as a new binding.
- At compile, an archived major is refused and a deprecated major is used, with a warning in the
  log, so published prompts keep working.
- A gateway instance caches each resolved schema and block field list for 300 seconds, keyed by
  block and major. The compiled document of a major is immutable, and the cache bounds how long a
  status change goes unnoticed. The API function builds a new gateway for every request, so the
  cache serves repeated lookups of one block within a single request.
- The service adds each field's catalog title and description to the compiled schema where the
  schema has none. It never overwrites an existing value.
- Any failure to resolve fails the request closed with `PROMPTS-018`. The failures are a network
  error, a status other than 200, a body that is not JSON, an empty schema and an unresolvable
  block.
- The compile result carries `resolvedOutputSchema`: the resolved `schemaRef` document, or the
  inline `jsonSchema`, or nothing when the contract has neither.

## Interfaces

The contract is part of the draft and version bodies, of the compile result, and of the binding
validation result. The routes are in [API](api.md). The Schema API routes that the service calls
are `GET` `/schemas/blocks/by-namespace/{namespace}` and `GET`
`/schemas/blocks/{blockId}/versions/{major}/artifact`. The authorizer maps the caller to
`schemas:read`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-018` | 400 | The contract has neither or both of `schemaRef` and `jsonSchema` where one is required, a pass count below 1, a `passCount` that differs from the number of definitions, definitions with the wrong mode, a transcript contract with a `schemaRef`, a pass count other than 1 or a narrowed time range, or a schema that cannot be resolved. |
| `PROMPTS-022` | 400 | `passCount` is above the threshold. |
| `PROMPTS-024` | 400 | No definitions, more than 20, a missing or duplicate name, too many fields or enum values, identical field shapes, an invalid `maxTokens`, a bad binding or guidance, or a field the block cannot express. |

## Limits

| Limit | Value |
|---|---|
| Segment definitions per contract | 20 |
| Fields per segment definition | 20 |
| Enum values per field | 100 |
| Definition prompt | 10,000 characters |
| Field guidance description | 2,000 characters |
| Expanded field description | 2,000 characters |
| Cost-gate threshold | 6 passes by default |
| Schema cache lifetime, per gateway instance | 300 seconds |
| Schema API timeout | 5 seconds |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Versions](versions.md)
- [Compile](compile.md)
- [Schema](../schema/overview.md)
