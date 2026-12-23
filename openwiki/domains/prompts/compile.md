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

Compile turns a reference and variable values into a **provider-neutral intermediate representation
(IR)**: ordered messages of text and media parts, the output schema, generation settings, the derived
`needs` of the prompt and a token estimate. It never chooses a destination, never names a provider
field and never calls a model. The Models service owns that side: it translates the IR, checks that
the chosen model fits the `needs`, and runs the call.

## Rules and behaviour

### Request shapes

`POST /prompts/{prompt_ref}/compile` takes a prompt id or slug and one of three shapes:

| Shape | Fields | Who may call |
|---|---|---|
| Published | `version`, `label` or `range` (at most one), and `variables` | Any caller with `prompts:execute`. |
| Draft | `draft: true` and `variables` | A person with edit permission. The Models service forwards the person's identity. |
| Inline | `inline` content and `variables` | A pipeline node that carries its own prompt. |

With none of version, label or range, the reference binds the latest major. A service call must
name its tenant; a call without one is refused.

### Variable values

Values are checked against the declared variables: required, type, `allowedValues`, `min`, `max`,
`maxLength`. A media variable takes an asset reference and the number of items its `count` allows;
the service never reads the bytes. A failed value is `PROMPTS-007`.

### Rendering

The compiler walks the body once. `{{role}}` starts a message, `{{media}}` and `{{voice}}` become
parts that carry the variable name, purpose and strength, `{{outputSchema}}` becomes the schema as
text, and a `messages` variable splices its turns at its position. A media variable the body never
places is attached by purpose. Cache boundaries are marked on text parts (automatic, explicit or off).
One render budget covers the whole prompt: at most 1,000,000 `{{#each}}` iterations and 4 MiB of
output; either limit is `PROMPTS-016`. There is no per-list cap, so a long transcript renders in full.

### The result

`domain.models.CompileResult` carries the resolved `version` (or `draft`), the `label` or `range`
used, the name and slug, `prompt_type`, `produces`, the `ir`, the `segmentation` block for a
segmentation prompt, the resolved `output`, `settings`, the `recommended_model`, `needs`,
`estimated_tokens`, the `content_digest` and non-blocking `warnings`. Publishing compile publishes
`PromptCompiled`; a draft compile publishes nothing.

### Binding validation

`POST /prompts/{prompt_ref}/bindings/validate` takes the variable names a node maps and, when the
call comes from a pipeline save, the pipeline and node. It reports unknown names, missing required
variables and, when a model is named, whether the model fits the prompt. A variable the node fills
itself (its manifest's `supplied_variables`) is not asked for. When the call carries the pipeline and
node, the service also writes the binding row; `POST /prompts/{prompt_ref}/bindings/remove` deletes
the rows when a pipeline delete is accepted. Archive and label delete read these rows.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /prompts/{prompt_ref}/compile` | `prompts:execute` | Compile a published version, the draft or inline content. |
| `POST /prompts/{prompt_id}/draft/compile` | `prompts:update` | Preview a draft compile. |
| `POST /prompts/{prompt_ref}/bindings/validate` | `prompts:read` | Validate a node's variable names. |
| `POST /prompts/{prompt_ref}/bindings/remove` | `prompts:read` | Remove a pipeline's binding rows. |
| `GET /prompts/{prompt_ref}/bindings` | `prompts:read` | List the pipelines and nodes that use the prompt. |

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-001` | 404 | The prompt does not exist. |
| `PROMPTS-002` | 404 | The version does not exist. |
| `PROMPTS-007` | 400 | A variable value failed validation. |
| `PROMPTS-009` | 400 | The prompt is archived. |
| `PROMPTS-016` | 400 | The rendered output exceeds the budget. |
| `PROMPTS-021` | 400 | A required binding is unresolved. |

## Limits

| Limit | Value |
|---|---|
| `{{#each}}` iterations per render | 1,000,000 |
| Rendered output | 4 MiB |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Versions](versions.md)
- [Output contracts](output-contracts.md)
- [Usage](usage.md)
