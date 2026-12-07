---
type: Domain Topic
title: Collections cover art
description: How a collection gets curated cover images in the poster, banner and square slots, how attribution is checked, how replaced images are released, and how the credits list works.
status: draft
owners:
- media-platform
sources:
- id: collections-cover-art
  title: backend/src/collections/api/routes/cover_art.py
  resource: ../../../backend/src/collections/api/routes/cover_art.py
- id: collections-services
  title: backend/src/collections/domain/services.py
  resource: ../../../backend/src/collections/domain/services.py
- id: collections-purge-sweep
  title: backend/src/collections/workers/purge_sweep/handler.py
  resource: ../../../backend/src/collections/workers/purge_sweep/handler.py
- id: shared-display-art
  title: layers/shared-utilities/python/shared_utilities/display_art.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/display_art.py
---

# Collections cover art

## Overview

A collection card shows a curated image. The image is presentation art, not an asset. The service
stores it in the Display bucket and records a description of it on the collection core row, in the
`cover_art` map, keyed by slot. The platform's media edge serves it under `/media/display/`. The
object is never registered as an asset, so it does not appear in asset search and does not count
toward `asset_count`. The same display art code stores the key art of entities.

## Rules and behaviour

- **Slots.** `poster` (aspect 2:3), `banner` (16:9) and `square` (1:1). A collection holds one
  image per slot. Any other slot fails with `VALIDATION_ERROR`.
- **Write.** `PUT` `/collections/{collectionId}/cover-art/{slot}` takes a JSON body with
  `imageBase64`, and optionally `crop`, `sourceAssetId` and `attribution`. No other field is
  accepted. The body carries the bytes and never a URL, so the service fetches no address that a
  caller supplies. The client crops the image to the slot before upload. The service does not crop.
- **Validation.** The base64 must be valid, with no stray characters. The service identifies the
  format from the bytes and ignores any declared type. It accepts JPEG, PNG, WebP and AVIF, and
  refuses SVG and GIF. An image may be at most 2 MiB and must measure at least 200 and at most
  4,096 pixels on each side.
- **Storage.** The object key derives from the tenant, the collection, the slot and a hash of the
  content, so the same bytes for the same slot always give the same key. The object carries the
  detected content type and a one-year immutable cache header.
- **Record.** The collection stores `mediaPath`, `objectKey`, `contentType`, `contentHash`,
  `sizeBytes`, `width`, `height`, `aspect`, `imageAspect`, `origin` (always `human`), `createdBy`,
  and when given `sourceAssetId`, `crop` and `attribution`. `aspect` is the slot's ratio.
  `imageAspect` is the stored image's own ratio, reduced. They differ when a caller uploads an
  image that is not cropped to the slot. `crop` is provenance only, and nothing renders it.
- **Authorization.** The route permission is `collections:update`, and the caller needs the edit
  capability on the collection. The check runs after the bytes are stored. When the check or the
  record write fails, the service tags the new object as superseded so that it does not remain.
- **Replacement.** A write to a slot that already holds an image replaces the record. The service
  tags the previous object as superseded, unless the new object has the same key. It first clears
  the tag on the new object, because a caller can choose bytes that an earlier write superseded.
- **Clear.** `DELETE` `/collections/{collectionId}/cover-art/{slot}` removes the slot's record and
  tags the object as superseded. The object is not deleted. A clear of an empty slot changes
  nothing and emits no event.
- **Release.** The tag is `medialake-superseded`. The Display bucket's lifecycle rule expires
  tagged objects after 30 days. A soft-deleted collection keeps its cover, and the purge sweep tags
  the covers when it deletes the collection. See [lifecycle](lifecycle.md).
- **Events.** A write or a clear updates the collection and emits `CollectionUpdated` with a
  `cover_art` change that holds the old and new `mediaPath`.
- **Response.** Both routes return the updated collection in the usual form.
- **Deployment.** The routes fail with `VALIDATION_ERROR` when the function has no
  `DISPLAY_BUCKET`.
- **Generic updates.** `PUT` `/collections/{collectionId}` and `POST` `/collections` do not accept
  cover art.

### Attribution

`attribution` describes the credit for an image from an outside source. It accepts `creatorName`,
`creatorUrl`, `creditLine`, `licenseCode`, `licenseUrl`, `sourcePageUrl`, `attributionRequired`
(default false) and `modifications` (at most 8 entries). Unknown fields are refused. When
`attributionRequired` is true, `creatorName`, `licenseCode`, `licenseUrl` and `sourcePageUrl` must
all be present, or the write fails with `VALIDATION_ERROR` before the service stores the image.

### Credits

`GET` `/collections/art-credits` returns one entry per collection and slot with art the caller can
read. Each entry holds the cover record plus `slot`, `collectionId` and `collectionName`.

- `attributedOnly` defaults to true and returns only entries that carry an attribution. False
  returns every cover.
- `limit` is 1 to 200, default 100.
- The read scans the table for active collections whose `cover_art` is not empty. A page can
  need several calls to cover a large tenant, so a caller follows `cursor` until it is empty.
- The service drops collections the caller cannot read.

The entities service has an equivalent route. Each domain answers for its own data, and a client
merges the two lists.

## Interfaces

| Route | Permission |
|---|---|
| `PUT` `/collections/{collectionId}/cover-art/{slot}` | `collections:update` |
| `DELETE` `/collections/{collectionId}/cover-art/{slot}` | `collections:update` |
| `GET` `/collections/art-credits` | `collections:read` |

The routes are in [API](api.md).

## Limits

| Limit | Value |
|---|---|
| Image size | 2 MiB |
| Image dimensions | 200 to 4,096 pixels per side |
| Formats | JPEG, PNG, WebP, AVIF |
| Base64 body | About 2.8 million characters (2 MiB as base64, plus 1,024) |
| Credits page | 1 to 200, default 100 |
| Modifications per attribution | 8 |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Entities](../entities/overview.md)
