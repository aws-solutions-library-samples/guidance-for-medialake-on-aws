---
type: Domain Topic
title: Me settings
description: How the Me service stores, validates, defaults and concurrently updates the appearance,
  localization and onboarding settings of a person.
status: draft
owners:
- media-platform
sources:
- id: me-settings-routes
  title: backend/src/me/api/routes/settings.py
  resource: ../../../backend/src/me/api/routes/settings.py
- id: me-api-models
  title: backend/src/me/api/models.py
  resource: ../../../backend/src/me/api/models.py
- id: me-api-repository
  title: backend/src/me/api/repository.py
  resource: ../../../backend/src/me/api/repository.py
- id: frontend-theme-sync
  title: frontend/src/stores/theme-sync.ts
  resource: ../../../frontend/src/stores/theme-sync.ts
- id: frontend-language-preference
  title: frontend/src/features/me/hooks/useLanguagePreference.ts
  resource: ../../../frontend/src/features/me/hooks/useLanguagePreference.ts
- id: frontend-time-zone-preference
  title: frontend/src/features/me/hooks/useTimeZonePreference.ts
  resource: ../../../frontend/src/features/me/hooks/useTimeZonePreference.ts
---

# Me settings

## Overview

Settings are three namespaces that a person writes through `GET /me/settings` and
`PATCH /me/settings`. The `appearance` and `localization` namespaces follow the person across
tenants. The `onboarding` namespace is separate for each tenant. A read always returns every requested
namespace with defaults applied, together with the list of namespaces the person has actually saved.

## Rules and behaviour

### Namespaces and defaults

| Namespace | Stored in | Key | Default |
|---|---|---|---|
| `appearance` | Item `USER#{u}` / `SETTINGS` | `mode` | `dark` |
| | | `theme` | `slate` |
| | | `tier` | `null` |
| | | `reduceEffects` | `false` |
| | | `showAgentDock` | `true` |
| `localization` | Item `USER#{u}` / `SETTINGS` | `language` | `en` |
| | | `timezone` | `null`, which means the zone of the device |
| `onboarding` | Item `TENANT#{t}#USER#{u}` / `SETTINGS` | `version` | `2` |
| | | `tours`, `checklists`, `offered` | `{}` |
| | | `sampleData`, `welcomeSeenAt` | `null` |
| | | `promptsDisabled` | `false` |

`showAgentDock` controls the box labelled "Ask the assistant" at the bottom of most pages.
`tier` names the theme catalogue that `theme` comes from: `builtin`, `custom` or `admin`.

### Reading

`GET /me/settings` accepts `namespace`, a comma-separated list. Without it, all three namespaces are
returned. A name that is not a namespace is ignored. The read is eventually consistent. Each item
is read once per request, and a read error propagates as an error response, so an outage does not
return defaults that a client could apply.

The response adds `savedNamespaces`, the requested namespaces that the person has stored at least
once. A client uses it to tell a chosen value from a default. The web application treats the stored
settings as authoritative after sign-in. For a saved namespace it applies the stored value. For an
unsaved one it uploads its local value. It keeps a local copy of appearance, language and time zone
for signed-out pages, and it uploads a local change the service never confirmed.

### Writing

`PATCH /me/settings` accepts `appearance`, `localization` and `onboarding`, each a partial object. At
least one must be present and not null.

1. The service groups the namespaces by the item that stores them. The personal namespaces share one
   item. `onboarding` is in the tenant item.
2. For each group it reads the item with a strongly consistent read and deep-merges the patch into
   the stored value, over the defaults. Objects merge key by key. Any other value replaces the stored
   one. A patch can set a value to `null`, but it cannot remove a key from a map.
3. It writes with one `UpdateItem` that sets only the changed namespaces. Each namespace has a
   revision attribute `rev_<namespace>`. The write is conditioned on the revision read in step 2, or on
   the attribute not existing for a namespace never written, and it increments the revision.
4. When the condition fails because another write changed a namespace, the service reads again and
   repeats from step 2, for at most 5 attempts. After the fifth failure it answers
   `409 CONFLICT`.
5. After all groups are written, it returns the complete settings from a strongly consistent read
   and publishes `SettingsUpdated` with the keys present in the request.

Writes to different namespaces never conflict. Two concurrent writes to the same namespace both
succeed, because the second re-reads and merges. The write is atomic for each item. A patch that
touches both a personal namespace and `onboarding` writes two items, one after the other, and the
second can fail after the first has succeeded.

Float values are stored as decimals. A value that is not a finite number is rejected with
`400 VALIDATION_ERROR`.

### Validation

The request model rejects a patch before any read. Every violation produces `400 BAD_REQUEST` whose
message names the field.

| Namespace | Rule |
|---|---|
| `appearance` | Only the keys `mode`, `theme`, `tier`, `reduceEffects` and `showAgentDock`. |
| | `mode` is `dark` or `light`. |
| | `theme` is a string matching `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, which covers theme slugs and UUIDs. |
| | `tier` is `builtin`, `custom`, `admin` or `null`. |
| | `reduceEffects` and `showAgentDock` are booleans. |
| `localization` | Only the keys `language` and `timezone`. |
| | `language` is `en` or `fr`, the languages the web application ships. |
| | `timezone` is `null` or a name that the IANA time zone database knows. |
| `onboarding` | Only the keys `version`, `tours`, `checklists`, `sampleData`, `welcomeSeenAt`, `offered` and `promptsDisabled`. |
| | `version` is an integer, and `promptsDisabled` is a boolean. |
| | `welcomeSeenAt` is a string of at most 40 characters. |
| | `tours`, `checklists` and `offered` are objects with at most 100 entries, and each key matches `^[a-z0-9][a-z0-9-]{0,63}$`. |
| | A tour entry has `status` (`in_progress`, `completed` or `dismissed`), `version` (1 to 10,000), `stepId` and `updatedAt`. |
| | A checklist entry has `dismissed`, `collapsed`, `manual` (an object keyed like the maps above) and `updatedAt`. |
| | An `offered` value is a boolean. |
| | `sampleData` has a required `loadedAt` and the lists `assetIds`, `collectionIds` and `entityIds`, each with at most 50 identifiers of 1 to 128 characters. |

Entries in `tours`, `checklists` and `sampleData` are validated in strict mode, so a string is not
coerced to a boolean or a number. Unknown fields in an entry are rejected. Fields that a patch omits
are not required, except `loadedAt` in `sampleData`.

## Interfaces

| Interface | Reference |
|---|---|
| `GET /me/settings`, `PATCH /me/settings` | [API](api.md) |
| `SettingsUpdated` | [Events](events.md) |
| Table items | [Me data model](overview.md#data-model) |

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `BAD_REQUEST` | The body violates a validation rule, or no namespace is present. |
| 400 | `INVALID_JSON` | The request body is not valid JSON. |
| 400 | `VALIDATION_ERROR` | A number in the patch is not finite. |
| 401 | `UNAUTHORIZED` | The request context has no tenant. |
| 403 | `FORBIDDEN` | The caller is not a user principal. |
| 409 | `CONFLICT` | Five attempts to write a namespace lost the revision race. |
| 429 | `RATE_LIMITED` | DynamoDB throttled the request. |

## Limits

| Limit | Value |
|---|---|
| Write attempts for one namespace group | 5 |
| Entries in one onboarding map in a patch | 100 |
| Identifiers in one `sampleData` list | 50 |

The service does not bound the total size of a stored settings item, which DynamoDB limits to 400 KB.
The validation rules bound each patch, and a repeated patch can grow the stored maps.

## Related

- [Overview](overview.md)
- [Lists](lists.md)
- [API](api.md)
- [Events](events.md)
