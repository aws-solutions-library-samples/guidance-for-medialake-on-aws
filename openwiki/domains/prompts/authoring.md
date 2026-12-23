---
type: Domain Topic
title: Prompt authoring
description: The content model of a prompt (one body with typed variables, or a segmentation definition set), the template language, the draft and its optimistic lock, and validation.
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
- id: prompts-compiler
  title: backend/src/prompts/domain/compiler.py
  resource: ../../../backend/src/prompts/domain/compiler.py
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-draft-routes
  title: backend/src/prompts/api/routes/draft.py
  resource: ../../../backend/src/prompts/api/routes/draft.py
- id: prompts-request-models
  title: backend/src/prompts/api/models.py
  resource: ../../../backend/src/prompts/api/models.py
- id: prompts-repositories
  title: backend/src/prompts/infra/repositories.py
  resource: ../../../backend/src/prompts/infra/repositories.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
---

# Prompt authoring

## Overview

A prompt's content is the same structure in the draft and in every version. A **standard** prompt is
one template body plus typed variables; a **segmentation** prompt is a set of definitions (and,
for a transcript timeline, an instruction body). The prompt type is chosen at creation and does not
change. An author edits content by replacing the draft. The output schema has its own page:
[output contracts](output-contracts.md).

## Rules and behaviour

### Content fields

| Field | Applies to | Meaning |
|---|---|---|
| `body` | standard (and the instructions of a transcript-timeline segmentation prompt) | The template. Variables are detected from it, never declared apart from it. |
| `variables` | both | Typed inputs: name, type, `required`, description, default and constraints. |
| `produces` | standard | `text`, `json`, `image`, `video` or `audio`. |
| `output` | standard | A JSON Schema or a Schema block reference, and `strict`. See [output contracts](output-contracts.md). |
| `cache` | both | `auto` (a cache boundary after the fixed prefix) or `off`. |
| `recommended` | both | A model or alias and generation settings. Advice only: the caller still chooses the model. |
| `definitions`, `time_source` | segmentation | What to segment, and whether the video model or the transcript supplies the times. |

Variable types are `text`, `number`, `boolean`, `list`, `object`, `messages`, `image`, `video`,
`audio`, `file`, `voice` and `character`. A media variable carries a purpose (`context`, `source`,
`reference`, `subject`, `style`, `mask`, `control`, `first_frame`, `last_frame`, `voice`,
`driving_audio`), a `count` range and the asset representation it wants. The body does not have
to place it: an unplaced media variable is attached by purpose.

### Template language

One single-pass parser (`domain/compiler.py`) with a closed grammar:

| Construct | Meaning |
|---|---|
| `{{path.to.value}}` | Substitute a value. |
| `{{#if x}}…{{else}}…{{/if}}` | Truthiness. |
| `{{#each xs}}…{{/each}}` | Iterate a list or object; `{{this}}`, `{{@index}}`, `{{this.field}}`. |
| `{{role "system"}}` | Start a message with that role. Text before the first role is a user message. |
| `{{media name}}` | Place a media variable (`{{media this}}` inside a loop). |
| `{{voice name}}` | Place a voice reference. |
| `{{outputSchema}}` | The output schema as text, so it can sit in the cached prefix. |
| `{{cache}}` | An explicit cache boundary. |

`{{> name}}` is reserved and refused (`PROMPTS-030`). A parse pass lists every referenced name with
the construct that used it, so the editor shows variables as chips and a declared type that
contradicts its use is a validation error. With `cache: auto` one boundary is placed after the
fixed text that comes before the first variable; explicit `{{cache}}` markers replace it.

### The draft

The draft is one row per prompt with a `baseVersion` and an optimistic lock: a save names the
`updatedAt` it read, and a stale save is a conflict. A save stores whatever can be stored and returns
a validation report; it publishes no event. A raised error means the content cannot be stored
as declared (a wrong type, a limit, a reserved field). A reported finding (an undeclared variable,
a construct that contradicts a type, a missing output schema) lets the author keep working; publish
refuses a draft that has errors.

### Derived values

Input modalities, `produces` and the `needs` of a prompt (vision, video, audio input, JSON output,
media counts per purpose, inline references, roles) are computed on every draft save and at publish.
They are never authored. The catalog filters on the published values.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /prompts/{prompt_ref}/draft` | `prompts:read` | Read the draft. |
| `PUT /prompts/{prompt_id}/draft` | `prompts:update` | Replace the draft. Returns the saved draft and the validation report. |
| `POST /prompts/{prompt_id}/draft/validate` | `prompts:update` | Validate the stored draft. |
| `POST /prompts/{prompt_id}/draft/compile` | `prompts:update` | Preview a compile of the draft. See [compile](compile.md). |

Request and response shapes are in [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-006` | 400 | Template syntax error (line and column in the message), or the first error of the validation report at publish. |
| `PROMPTS-007` | 400 | A variable value failed validation at render time. |
| `PROMPTS-013` | 403 | The prompt is owned by `system`. |
| `PROMPTS-015` | 400 | A per-prompt or per-tenant limit was exceeded. |
| `PROMPTS-018` | 400 | The output schema is invalid or cannot be resolved. |
| `PROMPTS-030` | 400 | `{{> name}}` was used. |
| `PROMPTS-031` | 400 | `variants` was sent; it is reserved. |
| `PROMPTS-032` | 400 | The content cannot be stored as declared. |
| `CONFLICT` | 409 | The draft was changed after the client read it. |

## Limits

| Limit | Value |
|---|---|
| Variables per prompt | 50 |
| Media variables per prompt | 20 |
| Definitions per segmentation prompt | 10 |
| Fields per definition | 20 |
| Reference images per definition | 4 |
| Cache markers honoured | 4 |
| Content size | 300 KiB |
| Name length | 100 characters |
| Tags | 20 |
| Labels per prompt | 10 |

## Related

- [Overview](overview.md)
- [Output contracts](output-contracts.md)
- [Versions](versions.md)
- [Compile](compile.md)
- [Catalog](catalog.md)
