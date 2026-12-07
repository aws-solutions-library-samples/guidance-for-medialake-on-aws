---
type: Domain Topic
title: Prompt versions and aliases
description: How a draft is published as an immutable version, how versions are deprecated, how aliases point at versions, and how a consumer learns that a newer version exists.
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
- id: prompts-alias-routes
  title: backend/src/prompts/api/routes/aliases.py
  resource: ../../../backend/src/prompts/api/routes/aliases.py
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

# Prompt versions and aliases

## Overview

A version is an immutable snapshot of a prompt's content. Versions are numbered 1, 2, 3 and so on
within a prompt, and the number of a version is never reused. An alias is a name that points at a
version number. A caller compiles a prompt by version, by alias, or through the default alias
`latest`. This page describes publishing, deprecation, aliases and the update-availability answer.

## Rules and behaviour

### Publish

`POST /prompts/{prompt_id}/versions` freezes the current draft into the next version. The service
runs these steps in order and stops at the first that fails, because a version cannot be edited
after it is written.

1. The prompt must not be owned by `system`.
2. The draft passes the shape rules of [authoring](authoring.md).
3. The validation report of the draft has no errors. The first error is returned as `PROMPTS-006`.
4. Template variables are applied to the content.
5. Schema-bound segment definitions are expanded and `partition` coverage rules are added. See
   [output contracts](output-contracts.md). The expansion pins each binding to a major.
6. The capability requirements are derived from the substituted content.
7. The binding gate refuses the publish with `PROMPTS-021` when a required template variable has no
   value. The refusal lists the unresolved bindings. A guardrail placeholder does not block the
   publish, because the caller binds a guardrail later.
8. The cost gate refuses a contract whose `passCount` is above the threshold with `PROMPTS-022`.
9. Every pinned schema is resolved, so a version that cannot compile is never created.
10. The next number, which is the latest published number plus one, must not exceed 100. Otherwise
    the publish is refused with `PROMPTS-015`.
11. One transaction writes the version, updates the prompt item and rewrites the draft.
12. The service publishes `PromptVersionPublished`.

The service applies only the gates that depend on the prompt itself: bindings and cost. The
capability gate and the integration gate depend on the destination, which the Models service
selects, so they run there.

The transaction does three things:

- It writes the version item. The write is conditional on the item not existing, so a concurrent
  publish of the same number is refused with `PROMPTS-008`.
- It sets `latest_published_version` and the `latest` alias to the new number, sets the status to
  `active` (the publish does not check whether the prompt is archived), and copies the category, modalities and capability requirements onto the prompt item.
- It rewrites the draft with the original, unsubstituted content, so the author keeps the template
  variables, and sets its `baseVersion` to the new number.

The version stores the substituted and expanded content. It also stores the prompt's name and slug
at that time, the release notes (at most 2,000 characters), the release time and the publisher.

### Content digest

Every version response carries `contentDigest`, and the publish event carries the same value. It is
`sha256:` followed by the hexadecimal SHA-256 of the version's content fields, serialized as JSON
with sorted keys and compact separators. Identity, names and audit times are not part of it. The
Agents service compares the digest of the copy it makes at agent and skill publish with the value
from the event.

### Reading versions

`GET /prompts/{prompt_ref}/versions` returns every version, newest first.
`GET /prompts/{prompt_ref}/versions/{version}` returns one version by number, and a number that
does not exist is refused with `PROMPTS-002`.

### Deprecation

`POST /prompts/{prompt_id}/versions/{version}/deprecate` marks a version `deprecated` and stores an
optional message of at most 2,000 characters. It publishes `PromptVersionDeprecated`.

- A deprecated version stays readable and still compiles. The service does not check the version
  status on compile.
- A deprecated version cannot become the target of an alias (`PROMPTS-011`). Aliases that already
  point at it keep pointing at it.
- Deprecation changes no other version and moves no alias.
- No route reverses a deprecation.
- Consumers that select versions, such as the Agents service, stop offering a deprecated version
  and keep any copy they already made.

### Aliases

Aliases are stored as a map on the prompt item, from alias name to version number.

- A publish sets the `latest` alias to the new version.
- `PUT /prompts/{prompt_id}/aliases/{alias}` points an alias at a version. The body carries
  `version`, at least 1. The target must exist (`PROMPTS-002`) and must not be deprecated
  (`PROMPTS-011`). A prompt holds at most 10 aliases, `latest` included, and a request that would
  add an eleventh is refused with `PROMPTS-015`. Pointing an existing alias elsewhere is always
  within the limit. The response carries the alias, the new version and the previous version.
- `DELETE /prompts/{prompt_id}/aliases/{alias}` removes an alias. Deleting `latest` is refused with
  `PROMPTS-010`, and deleting an alias that does not exist is refused with `PROMPTS-003`.
- `GET /prompts/{prompt_ref}/aliases` returns the map. Alias names are returned exactly as stored,
  so an alias such as `prod_eu` is not converted.
- Setting or deleting an alias publishes `PromptAliasUpdated` with the previous and the new
  version. The new version is empty for a delete. The event is an audit record. It does not
  invalidate any cache.
- The service refuses no alias name. It does not stop a caller from pointing `latest` at an older
  version, and the next publish moves it again.

### Update availability

`POST /prompts/update-availability` tells a consumer whether the prompt version it pinned is behind
the prompt's latest published version. The body has `refs`, a list of `{promptId, version}`.

- The answer has one row per distinct `{promptId}@{version}` pair, in request order. A row has the
  shared update-availability fields, `promptId` and `ref`, which is the pair as `{promptId}@{version}`.
- A pinned version lower than the latest published number gives the state `update_available`, with
  `currentVersion`, `latestVersion` and a remedy of kind `new_version` that suggests the latest.
  Publishing is additive, so the older version keeps working and the answer is never breaking.
- A pinned version that equals or exceeds the latest, or a prompt with no published version, gives
  the state `current`.
- A `promptId` that cannot be read as a prompt identifier in the tenant gives the state
  `no_lineage`. This includes a prompt that does not exist, a slug, and any read failure. The row is still returned, so a page renders whole.
- Prompt versions are integers, so the service does not use the SemVer comparison of the other
  domains.

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> published : publish
    published --> deprecated : deprecate
    deprecated --> deprecated : deprecate again
```

The diagram shows the status of one version. A version is created `published`, can become
`deprecated`, and is never deleted or edited.

| Status | Compile | New alias target |
|---|---|---|
| `published` | Allowed. | Allowed. |
| `deprecated` | Allowed. | Refused with `PROMPTS-011`. |

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /prompts/{prompt_id}/versions` | `prompts:publish` | Publish. Returns 201 with the version. |
| `GET /prompts/{prompt_ref}/versions` | `prompts:read` | List versions. |
| `GET /prompts/{prompt_ref}/versions/{version}` | `prompts:read` | Read one version. |
| `POST /prompts/{prompt_id}/versions/{version}/deprecate` | `prompts:publish` | Deprecate. |
| `GET /prompts/{prompt_ref}/aliases` | `prompts:read` | List aliases. |
| `PUT /prompts/{prompt_id}/aliases/{alias}` | `prompts:publish` | Set an alias. |
| `DELETE /prompts/{prompt_id}/aliases/{alias}` | `prompts:publish` | Delete an alias. |
| `POST /prompts/update-availability` | `prompts:read` | Check pinned versions. |

The events are `PromptVersionPublished`, `PromptVersionDeprecated` and `PromptAliasUpdated`. See
[events](events.md) and [API](api.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-002` | 404 | The version does not exist. |
| `PROMPTS-003` | 404 | The alias does not exist. |
| `PROMPTS-006` | 400 | The draft has a validation error at publish. |
| `PROMPTS-008` | 409 | The version number already exists, because of a concurrent publish. |
| `PROMPTS-010` | 409 | A caller tried to delete the `latest` alias. |
| `PROMPTS-011` | 409 | A caller tried to point an alias at a deprecated version. |
| `PROMPTS-013` | 403 | The prompt is owned by `system`, for publish and alias changes. |
| `PROMPTS-015` | 429 | The prompt already has 100 versions, or 10 aliases. |
| `PROMPTS-021` | 400 | A required template variable has no value. |
| `PROMPTS-022` | 400 | The contract's pass count is above the threshold. |

Publish also returns the schema and contract errors that [output contracts](output-contracts.md)
lists.

## Limits

| Limit | Value |
|---|---|
| Versions per prompt | 100 |
| Aliases per prompt, `latest` included | 10 |
| Release notes | 2,000 characters |
| Deprecation message | 2,000 characters |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Output contracts](output-contracts.md)
- [Compile](compile.md)
- [Events](events.md)
- [Agents](../agents/overview.md)
