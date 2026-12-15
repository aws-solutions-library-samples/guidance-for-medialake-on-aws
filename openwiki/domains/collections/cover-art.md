---
type: Domain Topic
title: Collections cover art
description: How a collection's poster, banner and square covers are set from an asset, an upload or the automatic choice, how the caller is authorized before any byte is stored, and how replaced images are released.
status: draft
owners:
- media-platform
sources:
- id: collections-cover
  title: backend/src/collections/domain/cover.py
  resource: ../../../backend/src/collections/domain/cover.py
- id: collections-cover-service
  title: backend/src/collections/domain/cover_service.py
  resource: ../../../backend/src/collections/domain/cover_service.py
- id: collections-cover-routes
  title: backend/src/collections/api/routes/cover.py
  resource: ../../../backend/src/collections/api/routes/cover.py
- id: collections-cover-adapters
  title: backend/src/collections/infra/cover_adapters.py
  resource: ../../../backend/src/collections/infra/cover_adapters.py
- id: collections-auto-cover
  title: backend/src/collections/domain/auto_cover.py
  resource: ../../../backend/src/collections/domain/auto_cover.py
- id: collections-lifecycle-adapters
  title: backend/src/collections/infra/lifecycle_adapters.py
  resource: ../../../backend/src/collections/infra/lifecycle_adapters.py
- id: collections-repositories
  title: backend/src/collections/infra/repositories.py
  resource: ../../../backend/src/collections/infra/repositories.py
- id: display-art
  title: layers/shared-utilities/python/shared_utilities/display_art.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/display_art.py
---

# Collections cover art

## Overview

A collection has three cover slots: `poster`, `banner` and `square`. Each slot shows an asset's
image, an uploaded image, or the automatic choice. A slot with no stored entry is automatic. An
uploaded cover lives in the Display bucket and is never registered as an asset, so it cannot
appear in asset search or in a collection's items. A [cover](../../GLOSSARY.md) is not an item.

## Rules and behaviour

### Sources

| Source | Stored on the row | What the interface shows |
|---|---|---|
| `asset` | The asset id and an optional representation. | The asset's image, resolved through Assets, so access follows the asset. |
| `upload` | The object key, the content type, the width and height, the size and an optional credit line. | The uploaded bytes, served by the image route. |
| `auto` | Nothing. | The first four items of the collection, by order key. |

Every entry records who set it (`setBy`, `user:{id}`, `service:{id}` or `api_key:{id}`) and when.
A pipeline sets a cover on the same route and under the same authorization as a person, with its
service identity, which is how the setter is recorded.

A collection response carries `cover` with one entry per slot. An asset entry shows `assetId` and
`representation`. An upload entry shows `hasImage`, `imagePath` (the route that serves it),
`width`, `height` and `credit`. `imagePath` is the `image-url` route below. An automatic entry shows `refs`, the ref keys of the first four
items. The storage key of an upload never leaves the service.

### Setting a slot

`PUT /collections/{id}/cover/{slot}` takes a `source` and only the fields that source accepts:
`assetId` and `representation` for `asset`, `imageBase64` and `credit` for `upload`, nothing for
`auto`. `DELETE /collections/{id}/cover/{slot}` resets the slot to `auto`. Both need the `editor`
level on an active collection, and the order of the work protects the live cover:

1. The service decides `editor` access first. Nothing has been decoded, fetched or stored, and
   nothing has been tagged for deletion, so a caller who may not edit cannot harm the live cover.
2. It checks the source. An asset must exist, which the service asks of Assets with the signed
   resolve route. A denied or unknown asset fails with `ASSET_NOT_FOUND`. An Assets failure fails
   the call and is never read as "does not exist". An upload is decoded from base64 and inspected.
3. An upload is stored under the content-addressed key
   `tenant/{tenantId}/collections/{collectionId}/cover/{sha256}`, so a retry writes the same
   object.
4. The service writes `cover.{slot}` with one conditional update of that slot.
5. Only after the row update succeeded does it tag the replaced upload for release, and only when
   no other slot still references the same key.

If step 4 fails after step 3, the new object is tagged unless the row references it by then.

An image must pass the shared presentation-art policy: the format is read from the bytes, never
from the declared type, and must be JPEG, PNG, WebP or AVIF. SVG and animated WebP are refused. The
image may carry no EXIF or XMP metadata and must be between 200 and 4,096 pixels on each side.

### Releasing images

Release means tagging an object `medialake-superseded`. The Display bucket's lifecycle rule
reclaims tagged objects. The tag is best effort and never fails a request. The service tags only
keys under `tenant/{tenantId}/collections/`. A replaced cover is tagged once the row does not
reference it any more. A purged collection's covers are kept in a progress row, and tagged after the core
row is deleted. An erased tenant's covers are not tagged: the erasure sweeper deletes the whole `tenant/{tenantId}/` folder at once (see [Erasing a tenant](lifecycle.md#erasing-a-tenant)).

When an asset is permanently deleted, the lifecycle worker resets every slot that names it to
`auto`, one conditional update per slot. A cover that someone changed in the meantime is left
alone.

### The automatic cover

The core row keeps `auto_cover`, the ref keys of the first four present items by order key. After
an item write, the service recomputes it only when the write can touch those four positions, merges
the head read from the index with what the write itself did (the index lags by about a second),
and writes only when the result differs. The write does not change the row's `version`. A failure
is logged, and the next write to the head tries again.

### Reading

`GET /collections/{id}/cover/{slot}/image` needs `viewer`. It answers 302 to a presigned URL that
is valid for 5 minutes, with `Cache-Control: private, no-store`. A slot that holds no upload
fails with `NOT_FOUND`.

`GET /collections/{id}/cover/{slot}/image-url` makes the same read check and answers 200 with
`{ "url": ..., "expiresAt": ... }` (UTC, ISO 8601) instead of a redirect. The UI uses this route:
a browser cannot follow the 302 of a credentialed fetch to the Display bucket, which has no CORS
rule and gets none. The UI reads the JSON through the API client, then sets the URL as the `src`
of an image, so the request to the bucket carries no credentials. It looks the URL up again when
less than 30 seconds of it remain.

`GET /collections/{id}/cover/credits` lists the credit lines of upload slots and the asset
reference of asset slots, so a viewer can attribute the image: the slot, the source, the credit or
the `assetId` and `representation`.

## Interfaces

| Route | Permission | Collection level |
|---|---|---|
| `PUT /collections/{id}/cover/{slot}` | `collections:update` | `editor` |
| `DELETE /collections/{id}/cover/{slot}` | `collections:update` | `editor` |
| `GET /collections/{id}/cover/credits` | `collections:read` | `viewer` |
| `GET /collections/{id}/cover/{slot}/image` | `collections:read` | `viewer` |
| `GET /collections/{id}/cover/{slot}/image-url` | `collections:read` | `viewer` |

The routes are in [API](api.md). A change to a cover raises `CollectionUpdated` with `cover` in
`changed_fields` (see [events](events.md)). The service reads Assets over the signed route
`POST /assets/resolve` with the capability `assets:read`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `COLLECTION_NOT_FOUND` | 404 | The collection does not exist or the caller cannot read it. |
| `FORBIDDEN` | 403 | The caller can read the collection and is below `editor`. |
| `COLLECTION_DELETED` | 409 | The collection is deleted. |
| `INVALID_SLOT` | 400 | The slot is not `poster`, `banner` or `square`. |
| `VALIDATION_ERROR` | 400 | The source is unknown, a field does not belong to the source, the base64 is invalid, or the image breaks the policy. |
| `IMAGE_TOO_LARGE` | 400 | The image is over 2 MiB. |
| `ASSET_NOT_FOUND` | 400 | The asset does not exist or the caller's tenant cannot read it. |
| `SERVICE_UNAVAILABLE` | 503 | Assets could not be reached or answered with an error. |
| `NOT_FOUND` | 404 | The slot has no uploaded image. |

## Limits

| Limit | Value |
|---|---|
| Image size | 2 MiB decoded |
| Image dimensions | 200 to 4,096 pixels per side |
| Credit line | 500 characters |
| Presigned image URL | 5 minutes |
| Items in the automatic cover | 4 |

## Related

- [Overview](overview.md)
- [Items and ordering](membership.md)
- [Lifecycle](lifecycle.md)
- [Assets](../assets/overview.md)
