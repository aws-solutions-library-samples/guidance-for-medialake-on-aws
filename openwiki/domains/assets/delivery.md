---
type: Domain Topic
title: Assets delivery
description: How a caller turns an asset into bytes it can use, through resolution, previews,
  thumbnails, share links and player links.
status: draft
owners:
- media-platform
sources:
- id: assets-resolve-asset
  title: backend/src/assets/api/routes/resolve_asset.py
  resource: ../../../backend/src/assets/api/routes/resolve_asset.py
- id: assets-resolve-batch
  title: backend/src/assets/api/routes/resolve_batch.py
  resource: ../../../backend/src/assets/api/routes/resolve_batch.py
- id: assets-resolve-service
  title: backend/src/assets/domain/resolve_service.py
  resource: ../../../backend/src/assets/domain/resolve_service.py
- id: assets-resolve-request
  title: backend/src/assets/domain/resolve_request.py
  resource: ../../../backend/src/assets/domain/resolve_request.py
- id: assets-resolver
  title: backend/src/assets/domain/resolver.py
  resource: ../../../backend/src/assets/domain/resolver.py
- id: assets-resolve-authz
  title: backend/src/assets/domain/resolve_authz.py
  resource: ../../../backend/src/assets/domain/resolve_authz.py
- id: assets-media-delivery
  title: backend/src/assets/domain/media_delivery.py
  resource: ../../../backend/src/assets/domain/media_delivery.py
- id: assets-playback-link
  title: backend/src/assets/domain/playback_link.py
  resource: ../../../backend/src/assets/domain/playback_link.py
- id: assets-playback-embed
  title: backend/src/assets/domain/playback_embed.py
  resource: ../../../backend/src/assets/domain/playback_embed.py
- id: assets-media-window
  title: backend/src/assets/infra/media_window.py
  resource: ../../../backend/src/assets/infra/media_window.py
- id: assets-thumbnail-crop
  title: backend/src/assets/api/routes/manage_thumbnail_crop.py
  resource: ../../../backend/src/assets/api/routes/manage_thumbnail_crop.py
- id: assets-share-links
  title: backend/src/assets/api/routes/manage_share_links.py
  resource: ../../../backend/src/assets/api/routes/manage_share_links.py
- id: assets-previews
  title: backend/src/assets/api/routes/asset_previews.py
  resource: ../../../backend/src/assets/api/routes/asset_previews.py
---

# Assets delivery

## Overview

A caller never chooses a file directly. It **resolves** an asset: it says which purposes it
accepts, in order of preference, and the service answers with the representation that matches,
its components and, optionally, signed URLs for them. Resolution is used by the player, the
asset page, pipelines and assistants. Downloads use the same ranking but have their own flow; see
[downloads](downloads.md).

## Rules and behaviour

### Resolution

`POST /assets/{assetId}/resolve` takes:

| Field | Meaning |
|---|---|
| `accepts` | An ordered list of purposes. Each entry is an exact `type/subtype` or a bare `type`, which stands for all its subtypes in registry order. An unregistered purpose is refused. |
| `constraints` | Optional pins: `representationId`, `representationVersionId` for an exact version, or `sourcePin {representationId, versionId}` for the derivative of a given source version. `allowReceiving: true` also resolves a location whose upload is still in progress. |
| `components` | `primary` (the default) for the representation's entry component, or `all`. |
| `sign` | `true` by default. `false` returns locations without minting URLs. |

- The first entry of `accepts` that has an eligible representation wins, and the response names
  the entry that matched, so a caller can tell when it got its second choice. Within one purpose
  the newest version wins. The declared preference always outranks recency.
- An eligible but unavailable representation is reported as such; the service never substitutes
  a different one.
- Whether a location's bytes can be read now comes from the shared storage classification (class,
  status, Intelligent-Tiering access tier and restore expiry), not from the status alone. A file
  that a lifecycle rule moved to an offline class answers `ASSET_RESOLVE_ARCHIVED`, and a
  retrieved copy past its expiry is offline again. Each resolved location carries its
  `storage_tier`. See [storage tiering](storage.md).
- The delivery URL depends on where the bytes live. Bytes in a managed bucket are served through
  CloudFront under `/media/`, authorized by the client's tenant-scoped signed cookie. Bytes in a
  connector bucket are served by a presigned S3 URL, in the same or another account. A managed
  location with no CloudFront domain configured falls back to a presigned URL.
- A `receiving` location (an upload still in progress; see [ingest](ingest.md)) resolves only
  when the caller sets `constraints.allowReceiving`. The component then reports
  `availability: "receiving"` with its URI and upload id, unsigned, because there is no object to
  sign; the caller reads the parts that have arrived with S3 GetPart. Source Media Info is such a
  caller.
- `POST /assets/resolve` resolves several asset references in one call and always answers
  `207`, with one result per reference. The `refs` body form takes up to 100 references (asset
  or asset segment) and is the batch read a surface uses to show items it holds by reference.
  Each result carries `result`: `found`, `not_found` or `no_access`. A `found` result with
  `include: ["display"]` carries `asset` with `id`, `kind` (`asset` or `asset_segment`), `title`,
  `type` (the media type), `status`, `trashed`, `thumbnailPath`, `proxyPath` and
  `durationSeconds`. `trashed` is true for a trashed asset, which is still found so the surface
  can say so. A purging asset is `not_found`. A caller without `assets:read` gets `no_access`
  for every reference, whether or not the asset exists. An entity reference has no `result`; its
  `decision` is `unsupported`, because entities are read through
  [`POST /entities/batch-get`](../entities/browse.md#batch-read-by-id). Collections hydrate in
  chunks of 100.
- `POST /assets/{assetId}/resolve/frame` resolves one frame of a frame-sequence or sprite
  representation, by frame number or timecode, without listing storage.

### Authorization

Resolution is authorized at the API edge (`assets:read`) and by the tenant-scoped asset lookup.
Every representation of an asset that a caller may read is resolvable, originals included. The
service makes no per-representation decision; `authorize_resolution` is the single place where
one would be added, and it allows every representation.

### Previews and thumbnails

- `POST /assets/previews` returns a few assets as cards for an assistant to show. A card's `status`
  and `durationMs` come from the rule the playback link uses (`playback_readiness` in
  `domain/playback_embed.py`): a file asset is `ready` when a viewing proxy is active, and a
  live-source asset is `ready` once its media timeline has begun, with the length of a complete
  one. `live` is true for a live-source asset whose timeline has begun and not ended.
- A card's poster is the asset's `still/thumbnail`. A live hour has none, so its poster is the
  newest frame of its `still/filmstrip` (`filmstrip_frame_key`): the scrub size's frame at
  `covered_until_seconds` minus one interval, which the record proves exists, so the bucket is not
  listed. The frames prefix gets the checks a file location gets (managed, the caller's tenant, a
  safe key). An hour with no filmstrip, and a growing source, get no poster; the viewer then shows
  the Media Lake mark.
- `PUT /assets/{assetId}/thumbnail-crop` sets the thumbnail's crop rectangle, in the pixels of the
  master, and regenerates the thumbnails. It needs `assets:edit`. `DELETE` clears it, and the thumbnails are regenerated
  automatically. `AssetThumbnailCropChanged` is published.

### Share links

`POST /assets/{assetId}/share-links` creates a link that gives access to the asset without
signing in. `GET` lists the asset's active links and `DELETE /assets/{assetId}/share-links/{linkId}`
revokes one. Creating a link needs an `active` asset.

### Player links

`POST /assets/{assetId}/playback-link` builds a link into the platform's own player for an
assistant to give to a user. The service builds it, because an assistant cannot know the
deployment's address and must not compose URLs.

- The link is `https://{ui-host}/assets/{assetId}?t={start}&te={end}`, from optional
  `startMs` and `endMs`. Times are checked against the asset's duration.
- `status` is `ready` when a playable proxy is active, `not_ready` when one is still being
  produced, and `unavailable` otherwise. `clipEnforced` is `false`: the player seeks to the start
  and highlights to the end, but does not stop there.
- The response carries no media URL; the player signs its own.
- When the caller identifies itself as an MCP client (`X-MCP-Client`) and the proxy is ready, the
  response also carries `embed`: CloudFront signed URLs for the proxy and poster only. They are
  valid for the asset's duration plus 15 minutes, at least 15 minutes and at most 4 hours; when
  the duration is unknown, for 4 hours.

A live-source asset, which is a watched source or a range cut from one, has no proxy file. Its
media is the source store's segments.

- Its `status` is `ready` once its media timeline has started. A complete one has a length, taken
  from its range or its timeline, and times are checked against it. A growing one has none.
- For an MCP client its `embed` carries `tams` instead of a video URL: one window of the store's
  segments, read from the Media service's `GET /media/tams/{assetId}/window` with the caller's own
  token and, for a call through the agent gateway, its run id. Each segment has the store's
  presigned URL, its start and its length in the asset's own milliseconds.
- When the source's video and audio are separate flows, `tams.segments` is the video flow's list
  and `tams.audio` carries the audio flow's list and, when it is a plain tag, its language.
- The window starts 5 seconds before `startMs`. Without `startMs` a complete asset plays from its
  start and a growing one plays its most recent ten minutes. Another part of the asset is another
  call with another `startMs`.
- The transcript in the embed is read for the window only.
- When the timeline's `clock` is `epoch_utc` or `epoch_tai`, `tams.wallOriginMs` is the UTC instant,
  in epoch milliseconds, of the asset's time 0. A TAI clock is read as 37 seconds ahead of UTC, and
  a declared `offsetSeconds` is added. An `unknown` clock gets no `wallOriginMs`.
- A complete live-source asset that has a managed proxy gets the file `embed` instead, as the
  resolve prefers a managed file once the asset is complete. A source rendition is not a managed
  proxy.
- Nothing is rendered or copied. When the window cannot be read, the response is the link alone.

## Interfaces

| Route | Purpose |
|---|---|
| `POST /assets/{assetId}/resolve` | Resolve one asset. |
| `POST /assets/resolve` | Resolve several asset references. |
| `POST /assets/{assetId}/resolve/frame` | Resolve one frame. |
| `GET /assets/{assetId}` | The asset tree: representations, components and locations. |
| `POST /assets/previews` | Assets as cards. |
| `PUT`, `DELETE /assets/{assetId}/thumbnail-crop` | Set or clear the thumbnail crop. |
| `POST`, `GET /assets/{assetId}/share-links`, `DELETE /assets/{assetId}/share-links/{linkId}` | Manage share links. |
| `POST /assets/{assetId}/playback-link` | Build a player link. |

## Errors

| Code | Condition |
|---|---|
| `REPRESENTATION_UNAVAILABLE` (404) | No representation matches `accepts` and `constraints`. The response carries the reason. |
| `ASSET_RESOLVE_ARCHIVED` (409) | The matching bytes exist but are offline. `error.retrievePath` names the route that retrieves them, beside `error.representationId` and `error.archivedComponentIds`; see [storage tiering](storage.md). |
| `ASSET_RESOLVE_AMBIGUOUS` (409) | One component was asked for, but the representation has several and no entry point. Ask for `components: "all"`. |
| `ASSET_RESOLVE_FRAME_OUT_OF_RANGE` (404) | The frame is outside the sequence. |
| `VALIDATION_ERROR` (400), with a message starting `INVALID_TIME_RANGE` | A player link's end is not after its start, or a time is beyond the asset's duration. |

## Limits

| Limit | Value |
|---|---|
| Embedded player URL validity | Asset duration plus 15 minutes, between 15 minutes and 4 hours |

## Related

- [Downloads](downloads.md)
- [Storage tiering](storage.md)
- [Data model](data-model.md)
- [Media](../media/overview.md)
