---
type: Domain Topic
title: Prompt compile and binding validation
description: How a published prompt version or a draft is rendered into the provider-neutral intermediate representation, and how a consumer's slot names are checked against a prompt.
status: draft
owners:
- media-platform
sources:
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-renderer
  title: backend/src/prompts/domain/renderer.py
  resource: ../../../backend/src/prompts/domain/renderer.py
- id: prompts-compiler
  title: backend/src/prompts/domain/compiler.py
  resource: ../../../backend/src/prompts/domain/compiler.py
- id: prompts-validation
  title: backend/src/prompts/domain/validation.py
  resource: ../../../backend/src/prompts/domain/validation.py
- id: prompts-compile-route
  title: backend/src/prompts/api/routes/compile.py
  resource: ../../../backend/src/prompts/api/routes/compile.py
- id: prompts-draft-routes
  title: backend/src/prompts/api/routes/draft.py
  resource: ../../../backend/src/prompts/api/routes/draft.py
- id: prompts-bindings-route
  title: backend/src/prompts/api/routes/bindings.py
  resource: ../../../backend/src/prompts/api/routes/bindings.py
- id: prompts-models
  title: backend/src/prompts/domain/models.py
  resource: ../../../backend/src/prompts/domain/models.py
- id: prompts-request-models
  title: backend/src/prompts/api/models.py
  resource: ../../../backend/src/prompts/api/models.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
---

# Prompt compile and binding validation

## Overview

Compile turns a prompt version and a set of slot values into an intermediate representation (IR):
role-tagged messages made of typed parts. The IR names no provider. The Models service selects a
destination, applies its own gates, translates the IR into the destination's request format and
calls the model. Compile never selects a destination, never calls a model and never writes to the
prompt. Binding validation is the authoring-time counterpart: it checks the slot names that a
consumer plans to supply, without rendering anything.

## Rules and behaviour

### Resolution

`POST /prompts/{prompt_ref}/compile` takes a prompt identifier or slug and these optional fields:

| Field | Meaning |
|---|---|
| `version` | A version number. When present it wins over `alias`. |
| `alias` | An alias name. The default is `latest`. |
| `slots` | A map of slot values. |
| `history` | Prior conversation turns, each with a `role` and `text`. |

- Resolution reads the alias or version fresh on every call.
- An archived prompt is refused with `PROMPTS-009`. An alias that does not exist is refused with
  `PROMPTS-003`, and a version that does not exist with `PROMPTS-002`.
- A deprecated version compiles.
- The call needs the permission `prompts:execute` and a tenant. A request that resolves to an empty
  tenant or to `system` is refused with an unauthorized error. The Models service calls this route
  as the `models-api` service principal, which sends `X-Tenant-ID`.
- After a successful compile the service publishes `PromptCompiled`.

### Slot values

The render starts by validating the supplied values against the declared slots. Keys that no slot
declares are ignored.

- A missing value takes the slot's `default`. A required slot with no default is refused with
  `PROMPTS-007`.
- The value must match the slot's type. A string must be one of `allowedValues` when the slot lists
  them. A number, which is never a boolean, must be within `min` and `max`. An array must have at
  least `minItems` and at most `maxItems` items. An object must be a map.
- A `static` slot renders its declared default whatever value the caller sends. A supplied value is
  still checked against the slot's type, bounds and PII policy first, so an invalid value is refused
  with `PROMPTS-007`.
- The PII policy runs after the type check. It scans strings, and the strings inside arrays and
  objects, but not map keys. The patterns are a US social security number, a 13 to 19 digit
  payment card number with optional spaces or hyphens, an email address and a ten-digit phone
  number with optional country code. They are a backstop for obvious cases and not a PII detector.
  - `allow` leaves the value unchanged.
  - `redact` replaces every match with `[REDACTED]` and lists the slot in `redactedSlots`.
  - `reject` refuses the request with `PROMPTS-007`.
- A string longer than `maxLength` is truncated. `maxTokens` truncates to four characters per
  token, and the smaller bound wins. Truncation raises no error.

### Rendering

1. The service evaluates each segment's `conditional` against the slot values and drops the
   segments whose conditional is false.
2. It renders each remaining segment in `order` by content type.
   - `text`: the rendered body. A body that renders to whitespace produces no part.
   - Media references: the rendered `mediaUrl`, or the rendered body when `mediaUrl` is empty. A
     reference that renders to nothing produces no part. The part's `mediaType` is the coarse class
     `image`, `video`, `audio` or `file`, not a MIME type.
   - `json_schema`: the inline schema as a `json_schema` part.
   - `schema_ref` and `output_contract`: the rendered body as a prefix, then the resolved schema
     as JSON with sorted keys (`json_schema_verbatim`, the default), as a bulleted description
     (`natural_language_summary`), or as a minimal example instance (`example_instance`). When the
     schema is unavailable, only the prefix is emitted. For a transcript contract the segment
     renders the generated timeline instructions.
   - `entity_ref`: one part per entity reference with its name, media URL, media type and
     description, then a text part for the body. Each entity appears once in `entityAnchors`.
3. Adjacent parts of the same role join one message, because destinations refuse consecutive
   turns with one role.
4. A transcript contract with no `output_contract` segment gets its timeline instructions appended.
   See [output contracts](output-contracts.md).
5. The history is folded in, as described below.
6. The service estimates the tokens as the number of characters of all text parts, and of the
   serialized schema of every `json_schema` part, divided by four and rounded up.

Rendering is a pure function of the version, the slot values and the history. Tool definitions,
the resolved output schema and the awaiting bindings are added after it.

### History

The caller owns the conversation. The prompt's history policy decides how much of it enters the IR.

| Policy | Result |
|---|---|
| `none` | No history. |
| `full` | Every supplied turn. |
| `windowed` | The last `window` turns, and none when no window is set. |
| `summarized` | One user message with the `text` of the first turn whose role is `summary` when one exists; a summary turn without `text` gives an empty message. Otherwise every supplied turn, because summarizing needs a model call that the service never makes. |

A turn becomes a message with the role it names when that role is valid and otherwise `user`. The
text comes from `text`, or from `content` when `text` is absent. A turn with no text is dropped.
The history messages follow any leading system messages and precede the rest of the prompt.

### Budgets

One budget covers a whole render, across all segments, so many modest segments cannot add up to a
response that no transport can carry.

- At most 1,000,000 `#each` iterations. The check runs before a loop starts.
- At most 4 MiB of output, measured as the text is produced and counted as JSON-escaped text,
  because that is its size in the compile response. A non-ASCII character counts as 6 bytes, and a
  character outside the Basic Multilingual Plane as 12.
- Either limit refuses the render with `PROMPTS-016`.

There is no cap on the length of one list. The remaining limits are the request size that the
platform accepts and the context window of the model. The service does not compare its
estimate with any model's window.

### The result

| Field | Content |
|---|---|
| `promptId`, `version`, `alias`, `name`, `slug`, `category` | Identity of what was compiled. `name` and `slug` are the values at compile time. |
| `modalityIo`, `capabilityRequirements` | Derived from the compiled content. |
| `ir` | `messages` (each with a `role` and `parts`), `entityAnchors` and `estimatedTokens`. A part has a `type` and, as applicable, `text`, `mediaUrl`, `mediaType`, `entityName`, `jsonSchema` and `cacheable`. |
| `toolDefinitions` | One entry per tool binding with a name, description and `inputSchema`. A binding with a `schemaRef` is resolved. A binding with neither schema gets an empty object schema. Conversion to a provider's tool format belongs to the Models service. |
| `outputContract`, `resolvedOutputSchema` | The contract and its resolved schema. See [output contracts](output-contracts.md). |
| `awaitingBindings` | Bindings the caller must still supply: guardrail placeholders that start with `$` and required template variables with no value. |
| `invocationContext` | The invocation mode, history policy, tool bindings and guardrail reference. |
| `redactedSlots` | The slots whose value was redacted. |

### Draft compile

`POST /prompts/{prompt_id}/draft/compile` renders the stored draft for the editor's live preview.

- It applies template variables and expands schema bindings in memory and stores neither result.
- It runs no gate, writes nothing and publishes no event, so an author can see the output that
  explains why a gate would refuse a publish.
- The result has version 0 and no alias.
- It needs `prompts:update`.

### Binding validation

`POST /prompts/{prompt_ref}/bindings/validate` answers whether a consumer can bind a prompt. A
pipeline node stores a prompt reference and a map of slot names to value expressions. The values
are resolved when the node runs and cannot be typed here, so this route checks names only.

- The body has `slotNames` (at most 100 names) and optionally `alias` (1 to 50 characters) and
  `version`.
- The service resolves an explicit `version` first. Otherwise, when the prompt has a published
  version, it resolves the alias, `latest` by default. A prompt with no published version resolves
  to its draft, so a prompt still in authoring is bindable and a pipeline can be created before the
  prompt is published.
- An archived prompt is refused with `PROMPTS-009`.
- The result gives `resolvedAgainst` (`version` or `draft`), the resolved `version` and `alias`,
  the slot declarations, `unknownSlots` (supplied and not declared), `missingRequiredSlots`
  (required, no default, not supplied), the modalities, the derived capability requirements, the
  output contract and `valid`, which is true when both lists are empty.
- It renders nothing and applies no gate.

Pipelines calls the route as the `pipelines-api` service principal when a pipeline is created or
updated, and refuses a binding that is not valid. The canvas calls it as the user, to build the slot
form from the returned declarations.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /prompts/{prompt_ref}/compile` | `prompts:execute` | Compile a published version. |
| `POST /prompts/{prompt_id}/draft/compile` | `prompts:update` | Preview a draft. |
| `POST /prompts/{prompt_ref}/bindings/validate` | `prompts:read` | Validate slot names. |

The compile route publishes `PromptCompiled`. See [events](events.md) and [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-001` | 404 | The reference matches no prompt. |
| `PROMPTS-002` | 404 | The version does not exist. |
| `PROMPTS-003` | 404 | The alias does not exist. |
| `PROMPTS-006` | 400 | A template syntax error, or nesting deeper than 5 levels. |
| `PROMPTS-007` | 400 | A required slot is missing, a value breaks its slot's type or bounds, or a `reject` slot holds personal data. |
| `PROMPTS-009` | 409 | The prompt is archived. |
| `PROMPTS-016` | 400 | The render exceeds the iteration or output budget. |
| `PROMPTS-017` | 400 | A segment conditional has a negation with no path. |
| `PROMPTS-018` | 400 | A schema that the content pins cannot be resolved. |
| `UNAUTHORIZED` | 401 | The request has no usable tenant. |

## Limits

| Limit | Value |
|---|---|
| `#each` iterations per render | 1,000,000 |
| Serialized output per render | 4 MiB |
| Template nesting depth | 5 |
| History turns per request | 200 |
| Characters in one history turn | 100,000 |
| Slot names in a binding validation | 100 |
| Token estimate | One token per 4 characters |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Output contracts](output-contracts.md)
- [Versions](versions.md)
- [Models](../models/overview.md)
- [Pipelines](../pipelines/overview.md)
