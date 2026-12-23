---
type: Domain Topic
title: Prompt versions and labels
description: Semantic versions computed from the prompt signature, publish, reference resolution, labels and update availability.
status: draft
owners:
- media-platform
sources:
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-validation
  title: backend/src/prompts/domain/validation.py
  resource: ../../../backend/src/prompts/domain/validation.py
- id: prompts-version-routes
  title: backend/src/prompts/api/routes/versions.py
  resource: ../../../backend/src/prompts/api/routes/versions.py
- id: prompts-label-routes
  title: backend/src/prompts/api/routes/labels.py
  resource: ../../../backend/src/prompts/api/routes/labels.py
- id: prompts-update-availability-route
  title: backend/src/prompts/api/routes/update_availability.py
  resource: ../../../backend/src/prompts/api/routes/update_availability.py
- id: prompts-update-availability
  title: backend/src/prompts/domain/update_availability.py
  resource: ../../../backend/src/prompts/domain/update_availability.py
- id: prompts-repositories
  title: backend/src/prompts/infra/repositories.py
  resource: ../../../backend/src/prompts/infra/repositories.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
- id: prompts-events
  title: backend/src/prompts/domain/events.py
  resource: ../../../backend/src/prompts/domain/events.py
---

# Prompt versions and labels

## Overview

Publishing freezes the draft into an immutable version with a **semantic number** (`MAJOR.MINOR.PATCH`).
The number is computed, not typed: the service diffs the draft's signature against the latest
version and names the smallest bump that keeps the promise to callers. Labels such as `production`
point at versions. A reference resolves to one version when it is compiled, so a new minor or patch
reaches the next run of every caller that follows its major.

## Rules and behaviour

### Signature and bump

A prompt's **signature** is the part of its content a caller depends on: variables (name, type,
required, purpose, count, constraints), `produces`, the prompt type, the output schema and the
segmentation definitions with their fields. Body wording, descriptions, guidance, settings and the
recommended model never break a caller.

| Bump | When |
|---|---|
| major | The prompt asks more of callers or promises less: a new required variable, a removed variable, a changed type, a changed `produces`, a narrower output schema. |
| minor | It asks less or promises more: an optional variable added, a new output field. |
| patch | Only wording changed. |

`POST /prompts/{prompt_id}/versions/preview` returns the computed bump, the next version, the
changes in plain language and the pipeline bindings that a major would leave on an older major.
The first version of a prompt is `1.0.0`.

### Publish

`POST /prompts/{prompt_id}/versions` runs, in order: shape, reported validation, Schema expansion,
the cost gate, the bump computation, then the write. The author may raise the computed bump and
never lower it (a lower bump is refused). Release notes and the labels to move onto the new version
travel with the request. The version stores the content, the bump, the name and slug at publish, a
`contentDigest` over the canonical content and a `signatureDigest`. The reserved `latest` label
moves with every publish. A published version is immutable (`PROMPTS-008`). Publishing writes
`PromptVersionPublished`.

### References and resolution

A caller names a prompt and at most one of an exact version, a label or a major range (`^2`).
Resolution is `version`, then `labels[label]`, then the newest version in the range, then `^` the latest
major. A pipeline node binds to a range by default, never to a moving label, so a major bump is
a change the author makes on purpose. `GET /prompts/{prompt_ref}/resolve` returns the exact
version a reference names without rendering it.

### Labels

`PUT /prompts/{prompt_id}/labels/{label}` creates or moves a label and `DELETE` removes it.
Moving a label is how a rollback is done. `latest` is managed by publish and is never moved by
hand. A label that pipeline bindings use cannot be deleted, and moving it returns the bindings for
confirmation. A prompt has at most 10 labels. A move writes `PromptLabelMoved`.

### Update availability

`POST /prompts/update-availability` answers, for up to a page of prompt references, whether a newer
version exists on the same major (a minor or patch) or only on a later major. A prompt whose lookup
fails answers `no_lineage` so a page renders whole. Prompts imported from a template answer through
the templates update-availability route instead.

### Rollback

A pipeline rollback restores the pipeline's saved bindings. A prompt rollback is a label move;
nothing in a published version is edited.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> active : create
    active --> active : publish (new immutable version)
    active --> archived : archive
    archived --> active : restore
```

The diagram shows the prompt, not a version. A version has no status of its own: it is immutable and
selectable while its prompt is active.

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `GET /prompts/{prompt_ref}/versions` | `prompts:read` | List versions, newest first. |
| `GET /prompts/{prompt_ref}/versions/{version}` | `prompts:read` | Read one version. |
| `POST /prompts/{prompt_id}/versions/preview` | `prompts:publish` | Preview the bump. |
| `POST /prompts/{prompt_id}/versions` | `prompts:publish` | Publish the draft. |
| `GET /prompts/{prompt_ref}/resolve` | `prompts:read` | Resolve a reference. |
| `GET /prompts/{prompt_ref}/labels` | `prompts:read` | List labels. |
| `PUT /prompts/{prompt_id}/labels/{label}` | `prompts:publish` | Create or move a label. |
| `DELETE /prompts/{prompt_id}/labels/{label}` | `prompts:publish` | Delete a label. |
| `POST /prompts/update-availability` | `prompts:read` | Update availability for a page of references. |

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-002` | 404 | The version does not exist. |
| `PROMPTS-008` | 400 | A published version cannot change. |
| `PROMPTS-004` | 409 | The prompt or label is used by pipeline bindings. |
| `PROMPTS-015` | 400 | The prompt reached the version or label limit. |
| `PROMPTS-033` | 404 | The label does not exist on the prompt. |

## Limits

| Limit | Value |
|---|---|
| Versions per prompt | 1,000 |
| Labels per prompt | 10 |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Compile](compile.md)
- [Catalog](catalog.md)
- [Events](events.md)
