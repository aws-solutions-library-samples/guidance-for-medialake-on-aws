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

A standard prompt that produces `json` declares an `output`: a JSON Schema, or a reference to a
Schema block (`blockId` and `major`), plus `strict`. The schema is rendered into the prompt where the
body places `{{outputSchema}}` and is passed to the destination so the Models service can enforce or
check it. A **segmentation** prompt declares definitions instead; the destination model is asked for
time-coded segments, one set per definition.

## Rules and behaviour

### Standard output

- `produces` is `text`, `json`, `image`, `video` or `audio`. Only `json` takes an `output`.
- A schema reference is expanded at publish through the Schema gateway, so the published version holds
  the exact schema it was published with. A missing or invalid schema is `PROMPTS-018`.
- A draft with `produces: json` and no output is reported as a validation error and refuses publish.
- The output schema is part of the signature: narrowing it is a major bump (see [versions](versions.md)).

### Segmentation definitions

Each definition is one extraction request for a video model and is billed by the destination as an
independent pass over the media.

| Property | Meaning |
|---|---|
| `id` | Identifier, unique within the prompt. |
| `description` | The instruction for this definition. |
| `coverage` | `sparse` (default) or `partition`. |
| `fields` | Field name, type, description, `enum` and `items`. |
| `schemaBinding`, `fieldGuidance` | Build the fields from a Schema block and guide each field. |
| `referenceImages` | Up to 4 image variables with the purpose `reference`. |
| `timeRanges` | Optional spans of the asset. |

A prompt has 1 to 10 definitions, a definition at most 20 fields, and a field at most 100 enum
values. A definition needs fields or a schema binding; `fieldGuidance` is allowed only with a binding
and must name at least one block field. The number of passes is derived from the definitions; it is
not authored. A pass count above the tenant's threshold is the cost gate (`PROMPTS-022`).

### Time source

`time_source` is `video_model` (the destination model reads the video) or `transcript_cues`. A
transcript-timeline prompt carries an instruction `body` and the model answers over the transcript
it is given, so any text model can run it; the compiler generates the timeline rules and the answer
schema where the body places `{{outputSchema}}`.

## Interfaces

Output contracts travel inside the draft and the version. See [authoring](authoring.md) and
[versions](versions.md). Request shapes are in [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-018` | 400 | The output schema is invalid or cannot be resolved. |
| `PROMPTS-022` | 400 | The pass count exceeds the tenant threshold. |
| `PROMPTS-024` | 400 | A segment definition is invalid. |

## Limits

| Limit | Value |
|---|---|
| Definitions per prompt | 10 |
| Fields per definition | 20 |
| Enum values per field | 100 |
| Reference images per definition | 4 |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Versions](versions.md)
- [Compile](compile.md)
