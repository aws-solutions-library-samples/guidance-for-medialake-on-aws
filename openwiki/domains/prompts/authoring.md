---
type: Domain Topic
title: Prompt authoring
description: The content model of a prompt, the template language, the draft and its optimistic lock, validation, and derived capability requirements.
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
- id: prompts-substitution
  title: backend/src/prompts/domain/substitution.py
  resource: ../../../backend/src/prompts/domain/substitution.py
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

A prompt's content is the same structure in the draft and in every version. It has a category,
declared input and output modalities, an ordered list of segments, slots, template variables, an
optional output contract, an invocation context and a free-form metadata map. An author edits it
by replacing the draft. This page describes the parts of the content other than the output
contract, which has its own page: [output contracts](output-contracts.md).

## Rules and behaviour

### Content fields

| Field | Meaning |
|---|---|
| `category` | What kind of work the prompt does: `chat`, `completion`, `vision`, `image_gen`, `video_gen`, `audio`, `embedding`, `tool` or `video_analysis`. |
| `modalityIo` | The declared input modalities (`text`, `image`, `video`, `audio`, `file`) and output modalities (`text`, `image`, `video`, `audio`, `json`, `timecoded_segments`). |
| `segments` | The ordered pieces of the prompt. |
| `slots` | The render-time values the segments reference. |
| `templateVariables` | Structural substitutions applied at publish. |
| `outputContract` | The shape the answer must follow. Optional. |
| `invocationContext` | The invocation mode, the history policy, tool bindings and a guardrail reference. |
| `metadata` | An open map. A template variable can write into it. |

The capability requirements are not authored. The service derives them; see the section on
derivation below.

### Segments

A segment has a `role` (`system`, `user`, `assistant`, `tool` or `none`), a `contentType`, a
`templateBody`, an `order`, an optional `conditional` and a `cacheable` flag. The role `none` is for
destinations that have no role concept. Segments render in ascending `order`, and ties keep list
order. A body keeps its whitespace exactly as written.

| Content type | Carries | Required fields |
|---|---|---|
| `text` | Text from the body. | None. |
| `image_ref`, `video_ref`, `audio_ref`, `file_ref` | A media URL. | `mediaUrl` or a `templateBody` that renders a URL. |
| `json_schema` | An inline JSON Schema passed through as a part. | A non-empty `jsonSchema`. |
| `schema_ref` | A Schema block major rendered into the prompt as text. | `schemaRef` (`blockId`, `major` of at least 1) and `renderAs`. |
| `output_contract` | The prompt's own output contract rendered as text. | A contract with a schema, an inline schema, or `timeSource` `transcript_cues`. |
| `entity_ref` | Named visual anchors plus prose. | 1 to 10 `entityRefs`. |

- `renderAs` is `json_schema_verbatim`, `natural_language_summary` or `example_instance`.
- An entity reference name matches `^[a-zA-Z0-9_-]{1,64}$` and is unique within the segment. The
  name is written into the prompt as `<@name>`, so it must not need escaping.
- A segment `conditional` is an expression over slot values: a path, a negated path (`!path`), or a
  path compared with `==` or `!=` to a literal. A literal is a quoted string, `true`, `false`,
  `null`, `none`, an integer or a number, and any other text is read as a string. A segment whose
  conditional is false is left out of the render. A negation with no path after it is refused with
  `PROMPTS-017` when the prompt is compiled.
- A `schema_ref` segment and an `output_contract` segment differ in purpose. The first shows the
  model a schema as reference text. The second restates the contract that the Models service
  enforces on the response.

### Template language

Segment bodies, and the `mediaUrl` of a media segment, are templates in a small fixed language.
The compiler is a single-pass parser and renderer. It is not a general template engine and has no
extension points.

| Syntax | Behaviour |
|---|---|
| `{{name}}` | Substitutes the slot value. A dotted path such as `{{user.name}}` descends into objects. A missing value renders as an empty string, and a boolean as `true` or `false`. |
| `{{#if path}}...{{else}}...{{/if}}` | Renders the first branch when the value is truthy and otherwise the `else` branch, which is optional. |
| `{{#each path}}...{{/each}}` | Renders the body once per list item. A value that is not a list renders nothing. |
| `{{this}}`, `{{this.field}}`, `{{@index}}` | The current item, a field of it, and its zero-based position, inside `#each`. |

- Blocks nest at most 5 levels deep.
- A value substituted into the output is never parsed as template syntax again.
- A syntax error carries a 1-based line and column. The errors are an empty tag, an unknown block
  tag, a closing tag with no opener, and an unclosed `#if` or `#each`.
- Limits on rendering work and output size apply at compile time. See [compile](compile.md).

### Slots

A slot declares a value that the caller supplies at compile time.

| Property | Meaning |
|---|---|
| `name` | Matches `^[a-zA-Z_][a-zA-Z0-9_]*$` and is unique within the prompt. |
| `type` | `string`, `number`, `boolean`, `array` or `object`. |
| `sourceBinding` | Where the value comes from: `user_input` (default), `agent_context`, `conversation_history`, `tool_output` or `static`. |
| `piiPolicy` | `allow` (default), `redact` or `reject`. |
| `required`, `default` | A required slot with no default must be supplied. |
| `maxLength`, `maxTokens` | Truncation bounds for a string value. |
| `allowedValues` | For a string slot, the accepted values. |
| `min`, `max` | For a number slot. |
| `minItems`, `maxItems` | For an array slot. |

A slot bound to `static` must declare a default. A `maxLength` or `maxTokens` below 1 is refused.
How a value is checked, redacted and truncated is described in [compile](compile.md).

### Template variables

A template variable is the second variable system. It rewrites a structural field of the prompt
once, at publish, and the version freezes the result. A name belongs to exactly one system: a name
used as both a slot and a template variable is refused.

- `substituteInto` is a pointer into the stored content, written with the stored field names, for
  example `segments[0].template_body` or `output_contract.schema_ref.block_id`. A pointer starts
  with `segments[`, `output_contract.`, `invocation_context.` or `metadata.`.
- A pointer into slot territory is refused: `slots`, `source_binding` or `pii_policy`.
- A pointer must address an existing field. Under `metadata.` the key is created when it is
  missing. Any other missing field, or a list index that does not exist, is refused, so a mistyped
  pointer cannot publish a prompt that only appears to be parameterized.
- A variable with no `value` is skipped. A required variable that is still unbound at publish is
  refused by the binding gate. See [versions](versions.md).
- The compile route does not accept template variables, because they are frozen into the version.

### Invocation context

- `invocationMode` is `single_shot` (default), `agent_step`, `workflow_node` or `chat_turn`.
- `historyPolicy` has a `kind` of `none` (default), `full`, `windowed` or `summarized`, and a
  `window` for `windowed`. See [compile](compile.md).
- `toolBindings` list the tools the destination should expose. Each has a name, a description and
  either an inline `inputSchema` or a pinned `schemaRef`.
- `guardrailRef` names a guardrail. A value that starts with `$` is a placeholder that the caller
  must bind, and it is reported as an awaiting binding on every compile.

### The draft

- `PUT /prompts/{prompt_id}/draft` replaces the whole draft. `category` and `modalityIo` are
  required. A field that the request leaves out takes its default. An explicit `null` for
  `outputContract` clears it.
- The request may carry the header `If-Unmodified-Since-Version` with the `updatedAt` value that
  the client last read. When the stored draft has a different `updatedAt`, the save is refused
  with a conflict error. Without the header the save is unconditional. A publish rewrites the draft, so a save prepared
  before the publish is refused.
- The save refuses content whose shape cannot be stored, as listed under Errors. It accepts content
  that has softer problems and returns them in the validation report, so an author can save work
  in progress.
- A draft must hold at least one segment to be saved.
- While the prompt has no published version, each save also updates the category, modalities and
  capability requirements on the prompt item, so the catalog filters match the draft. After the
  first publish those facets describe the published version and do not follow the draft.
- The draft records the version it was based on (`baseVersion`). A publish sets it to the new
  version.
- `POST /prompts/{prompt_id}/draft/validate` returns the validation report for the stored draft
  without changing it.
- A prompt owned by `system` cannot be edited.

### Validation report

The report has `valid`, a list of `errors` and a list of `warnings`. Each issue has a code, a
message and, where known, the field, the segment and a line and column.

| Finding | Severity | Code |
|---|---|---|
| A template syntax error in a segment body or media URL, with line and column. | Error | `PROMPTS-006` |
| A slot that a body references and the prompt does not declare. | Error | `PROMPTS-006` |
| A `{{ref:...}}` placeholder left anywhere in the content. | Error | `PROMPTS-025` |
| A slot that is declared and never referenced. | Warning | `PROMPTS-006` |
| An unresolved binding: a guardrail placeholder, or a required template variable with no value. | Warning | `PROMPTS-021` |

The `{{ref:...}}` placeholder is how a template package names a sibling resource. Import replaces
it with the identifier that the resource received in the tenant. A placeholder that remains
would be stored as literal text, so the report treats it as an error, and publish refuses it.
Only text-bearing segments are checked for slots: the `json_schema` and `entity_ref` segments are
skipped.

### Derived capability requirements

The service computes the capability requirements from the content whenever it saves a draft in an
unpublished prompt, publishes, compiles and validates bindings. The rules are:

| Requirement | True when |
|---|---|
| `needsRoles` | The segments use more than one role other than `none`, or any segment has the role `system`. |
| `needsMultimodal` | Any segment is a media reference or an entity reference, or a non-text input modality is declared. |
| `needsToolUse` | The invocation context has at least one tool binding. |
| `needsJsonOutput` | The prompt has an output contract, or declares the `json` output modality. |
| `needsTimeBasedSegmentation` | The contract does not use `timeSource` `transcript_cues`, and the prompt declares the `timecoded_segments` output modality, has the category `video_analysis`, or uses the enforcement mode `segment_definition_array`. |
| `needsEntityAnchor` | Any segment is an `entity_ref` segment. |
| `needsStreaming` | Carried over from the stored content. The service does not derive it. |

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /prompts/{prompt_ref}/draft` | `prompts:read` | Read the draft. |
| `PUT /prompts/{prompt_id}/draft` | `prompts:update` | Replace the draft. Returns the saved draft and the validation report. |
| `POST /prompts/{prompt_id}/draft/validate` | `prompts:update` | Validate the stored draft. |
| `POST /prompts/{prompt_id}/draft/compile` | `prompts:update` | Preview a compile. See [compile](compile.md). |

Request and response shapes are in [API](api.md). A draft save publishes no event.

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-007` | 400 | No segments, too many segments or slots, a duplicate segment identifier, a segment or total body over its length limit, an invalid or duplicate slot name, a static slot with no default, a media segment with no URL. |
| `PROMPTS-018` | 400 | A `schema_ref` segment without a `schemaRef` or `renderAs`, a `json_schema` segment without a schema, an `output_contract` segment with no contract to render. |
| `PROMPTS-019` | 400 | More than 50 template variables, an invalid or duplicate variable name, a name shared with a slot, a pointer in slot territory or outside the allowed prefixes, or a pointer that addresses no field. |
| `PROMPTS-023` | 400 | An entity reference segment with no references, more than 10, an invalid name, or a duplicate name. |
| `PROMPTS-006` | 400 | At publish, the first error of the validation report. |
| `PROMPTS-013` | 403 | The prompt is owned by `system`. |
| `CONFLICT` | 409 | The draft was changed after the client read it. |

Request parsing rejects values outside the field limits below with a validation error before the
domain rules run. A request without `category` or `modalityIo` is rejected the same way.

## Limits

| Limit | Value |
|---|---|
| Segments per prompt | 100 |
| Slots per prompt | 50 |
| Template variables per prompt | 50 |
| Characters in one segment body | 100,000 |
| Characters in all segment bodies | 500,000 |
| Segment identifier | 100 characters |
| Segment `conditional` | 500 characters |
| `mediaUrl` | 2,000 characters |
| Entity references per segment | 10 |
| Slot, variable and tool name | 100 characters |
| Slot or variable description | 500 characters |
| Tool bindings | 50 |
| Tool description | 1,000 characters |
| `guardrailRef` | 200 characters |
| Modalities per direction | 10 |
| Template nesting depth | 5 |

## Related

- [Overview](overview.md)
- [Output contracts](output-contracts.md)
- [Versions](versions.md)
- [Compile](compile.md)
- [Catalog](catalog.md)
