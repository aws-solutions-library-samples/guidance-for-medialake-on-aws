---
type: Domain Topic
title: Prompt catalog
description: How prompts are created, named, referenced, listed, renamed, archived, restored and duplicated, and how name history is recorded.
status: draft
owners:
- media-platform
sources:
- id: prompts-services
  title: backend/src/prompts/domain/services.py
  resource: ../../../backend/src/prompts/domain/services.py
- id: prompts-naming
  title: backend/src/prompts/domain/naming.py
  resource: ../../../backend/src/prompts/domain/naming.py
- id: prompts-routes
  title: backend/src/prompts/api/routes/prompts.py
  resource: ../../../backend/src/prompts/api/routes/prompts.py
- id: prompts-repositories
  title: backend/src/prompts/infra/repositories.py
  resource: ../../../backend/src/prompts/infra/repositories.py
- id: prompts-pipelines-gateway
  title: backend/src/prompts/infra/pipelines_gateway.py
  resource: ../../../backend/src/prompts/infra/pipelines_gateway.py
- id: prompts-errors
  title: backend/src/prompts/domain/errors.py
  resource: ../../../backend/src/prompts/domain/errors.py
- id: prompts-models
  title: backend/src/prompts/domain/models.py
  resource: ../../../backend/src/prompts/domain/models.py
- id: name-history
  title: layers/shared-utilities/python/shared_utilities/name_history.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/name_history.py
---

# Prompt catalog

## Overview

The catalog is the set of prompt items in a tenant. Each item has an identifier (a ULID), a
display name, a slug, a description, tags, an owner, an optional team, a lifecycle status and a
copy of the facets of the latest published version. This page describes how an item is created and
found, how its name and slug are governed, and how it is archived and restored. The content of a
prompt is described in [authoring](authoring.md), and its versions in [versions](versions.md).

## Rules and behaviour

### Creation

- A new prompt starts as `draft` with an editable draft and no published version. The caller
  becomes the owner. The category defaults to `chat` until the draft says otherwise.
- The request needs a `name` of 1 to 100 characters. The `description` is at most 2,000 characters
  and `tags` has at most 20 entries. The request may carry an initial `draft`; when the draft has
  segments, its shape is validated as for a draft save. See [authoring](authoring.md).
- A tenant may hold at most 1,000 prompts. The count excludes archived prompts. A create over the
  limit is refused with `PROMPTS-015`.
- The create writes the prompt item, the name marker, the slug marker, the draft and name revision
  1 in one transaction, so a collision on either marker leaves nothing behind.
- The service publishes `PromptCreated` after the transaction commits.

### Names

- A display name is unique within a tenant, compared without regard to case and with runs of
  whitespace collapsed. A collision is refused with `PROMPTS-005`.
- An archived prompt keeps its name marker, so its name stays reserved.
- Renaming swaps the name marker, updates the item, appends the old name to `previous_names` and
  writes the next name revision in one transaction. The transaction is conditioned on the revision
  that the caller read, so two concurrent renames cannot record the same revision number.
- The list search matches the current name and every previous name.

### Slugs

- A slug is the stable reference of a prompt. It is made of lower case letters and digits and single
  hyphens, has no leading or trailing hyphen, and has at most 60 characters. Its pattern is:

  ```text
  ^[a-z0-9](?:-?[a-z0-9]){0,59}$
  ```

- An authored slug is taken as written. A slug that does not match is refused with `PROMPTS-027`,
  and one that is already held in the tenant is refused with `PROMPTS-026`.
- When the request has no slug, the service derives one from the name. It keeps ASCII letters and
  digits, turns every other run of characters into one hyphen, cuts the result to 60 characters
  and uses `prompt` when nothing remains. A derived slug that is taken gets the suffix `-2`, `-3`
  and so on, up to `-50`. When all 51 candidates are taken, the create or rename fails with an
  unhandled error and no domain error code.
- The slug follows the name while the prompt has no published version. A rename then derives a new
  slug and moves the slug marker. After the first publish the slug is fixed, because a pipeline may
  bind it, and a rename leaves it unchanged.

### References

A route that reads a prompt takes `{prompt_ref}`, which is an identifier or a slug. A route that
changes a prompt takes `{prompt_id}` and accepts only the identifier. The service resolves a
reference in this order:

1. A prompt item with that identifier.
2. The slug marker with that slug.
3. For a reference that is a valid slug, a scan of the tenant's prompts, archived ones included,
   filtered by slug. One match is claimed by writing a slug marker with a conditional put, and a
   lost race returns the owner of the marker that won. More than one match is refused with
   `PROMPTS-028`, which names the matching identifiers.

A reference that matches nothing is refused with `PROMPTS-001`. The scan in step 3 covers prompts
that have a slug but no marker, so a read through that path can write the marker.

### Listing

`GET /prompts` reads the tenant's items from the `GSI1` index, then filters, sorts and pages them
in memory.

| Parameter | Behaviour |
|---|---|
| `q` | Case-insensitive substring of the current or a previous name. |
| `category` | Exact category of the latest published version, or of the draft before the first publish. |
| `inputModality`, `outputModality` | The modality appears in the prompt's declared modalities. |
| `capability` | One facet: `needsRoles`, `needsToolUse`, `needsMultimodal`, `needsStreaming`, `needsJsonOutput`, `needsTimeBasedSegmentation` or `needsEntityAnchor`. Any other value is a validation error that lists the supported facets. |
| `tags` | Comma-separated. The prompt must carry every tag. |
| `status` | Exact status. Archived prompts appear only when this is `archived`. |
| `owner` | An owner identifier, or `me` for the caller. |
| `sort` | `name`, `createdAt` or `updatedAt`. Any other value sorts by `updatedAt`, newest first. |
| `pageSize`, `cursor` | 1 to 100 items, 20 by default. The cursor encodes an offset. |

### Archive and restore

- Archiving is refused with `PROMPTS-013` for a prompt owned by `system`. Archiving an archived
  prompt returns it unchanged and publishes nothing.
- Before it archives, the service asks the Pipelines API which active pipelines bind the prompt,
  once for the identifier and once for the slug when the slug differs. Any result refuses the
  archive with `PROMPTS-004`, which lists the pipelines. The call is signed as the `prompts-api`
  service principal and has a 5-second timeout.
- When the Pipelines API cannot be reached, answers with a status other than 200 or returns an
  unreadable body, the archive fails closed with a service-unavailable error. The service never
  archives without the answer.
- An archive records `deleted_at`, `deleted_by` and `scheduled_purge_at`, which is 90 days later,
  and publishes `PromptArchived`.
- A restore of a prompt that is not archived returns it unchanged. After `scheduled_purge_at` the
  restore is refused with `PROMPTS-012`. Otherwise the prompt returns to `active` when it has a
  published version and to `draft` when it has none, the archive fields are cleared and
  `PromptRestored` is published.
- An archived prompt cannot be compiled (`PROMPTS-009`) and cannot be validated against a binding.
  Reads of the item, its versions and its executions still work.
- Publishing a version or saving the draft of an archived prompt is not refused. A publish sets the
  status to `active` and leaves `deleted_at` and `scheduled_purge_at` in place.
- No worker removes a prompt when the window ends. The window only decides whether a restore is
  accepted.

### Duplicate

A duplicate creates a new prompt through the normal create path, so the tenant limit, the name
rule and the slug rule apply. The request carries the new `name`. The copy takes the description
and tags of the source and no team. Its draft is a copy of the source's latest published version,
or of the source's draft when the source has no published version.

### Name history

`GET /prompts/{prompt_ref}/name-history` returns the prompt identifier and its name revisions,
oldest first. Revision 1 is the creation. A compile result carries the prompt's name and slug at
compile time, and a version records the name and slug it had when it was published, so a reader
can use the history to relate an old name to the prompt as it is called today.

A stream worker, `name_history_relay`, announces each new `NAMEREV#` row as a `ResourceRenamed`
event. The event identifier is derived from the resource and revision, so a redelivery is
recognisable. The service writes no `TOMBSTONE#` row, so it never causes a `ResourceDeleted`
event. See [events](events.md).

## States and transitions

```mermaid
stateDiagram-v2
    [*] --> draft : create
    draft --> active : publish
    active --> active : publish
    draft --> archived : archive
    active --> archived : archive
    archived --> draft : restore, no published version
    archived --> active : restore, has published version
```

The diagram shows the lifecycle status of a prompt. The enumeration also defines `deprecated`, but
no operation of the service sets it.

| Status | Meaning |
|---|---|
| `draft` | No version has been published. Nothing can resolve the prompt. |
| `active` | At least one version is published. |
| `archived` | Soft-deleted. The prompt does not appear in the default list and cannot be compiled. |

## Interfaces

| Route | Permission | Purpose |
|---|---|---|
| `POST /prompts` | `prompts:create` | Create. |
| `GET /prompts` | `prompts:read` | List. |
| `GET /prompts/{prompt_ref}` | `prompts:read` | Read one prompt. |
| `PATCH /prompts/{prompt_id}` | `prompts:update` | Change `name`, `description` or `tags`. |
| `DELETE /prompts/{prompt_id}` | `prompts:delete` | Archive. |
| `POST /prompts/{prompt_id}/restore` | `prompts:delete` | Restore. |
| `POST /prompts/{prompt_id}/duplicate` | `prompts:create` | Duplicate. |
| `GET /prompts/{prompt_ref}/name-history` | `prompts:read` | Name revisions. |

The metadata update publishes `PromptUpdated`, which lists the changed fields. The full request
and response shapes are in [API](api.md), and the events in [events](events.md).

## Errors

| Code | Status | Condition |
|---|---|---|
| `PROMPTS-001` | 404 | No prompt has that identifier or slug in the tenant. |
| `PROMPTS-004` | 409 | Active pipelines bind the prompt, so it cannot be archived. |
| `PROMPTS-005` | 409 | The name is already used in the tenant, or a concurrent rename of the same prompt committed first. |
| `PROMPTS-012` | 409 | The 90-day restore window has passed. |
| `PROMPTS-013` | 403 | The prompt is owned by `system` and cannot be changed. |
| `PROMPTS-015` | 429 | The tenant already holds 1,000 prompts. |
| `PROMPTS-026` | 409 | An authored slug is already held in the tenant. |
| `PROMPTS-027` | 400 | An authored slug does not match the slug grammar. |
| `PROMPTS-028` | 409 | A slug matches more than one prompt. |
| `SERVICE_UNAVAILABLE` | 503 | The Pipelines API could not answer the archive check. |

## Limits

| Limit | Value |
|---|---|
| Prompts per tenant, archived prompts excluded | 1,000 |
| Name length | 1 to 100 characters |
| Slug length | 1 to 60 characters |
| Description length | 2,000 characters |
| Tags per prompt | 20 |
| Restore window | 90 days |
| Derived slug suffixes tried | `-2` to `-50` |
| List page size | 1 to 100, default 20 |

## Related

- [Overview](overview.md)
- [Authoring](authoring.md)
- [Versions](versions.md)
- [Events](events.md)
- [Pipelines](../pipelines/overview.md)
- [Provenance](../../concepts/provenance.md)
