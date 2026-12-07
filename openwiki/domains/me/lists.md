---
type: Domain Topic
title: Me lists
description: How the Me service stores and serves favorites, recent assets, search history and saved
  searches, including pagination, caps, expiry and validation.
status: draft
owners:
- media-platform
sources:
- id: me-favorites-routes
  title: backend/src/me/api/routes/favorites.py
  resource: ../../../backend/src/me/api/routes/favorites.py
- id: me-recent-assets-routes
  title: backend/src/me/api/routes/recent_assets.py
  resource: ../../../backend/src/me/api/routes/recent_assets.py
- id: me-search-state-routes
  title: backend/src/me/api/routes/search_state.py
  resource: ../../../backend/src/me/api/routes/search_state.py
- id: me-api-models
  title: backend/src/me/api/models.py
  resource: ../../../backend/src/me/api/models.py
- id: me-api-repository
  title: backend/src/me/api/repository.py
  resource: ../../../backend/src/me/api/repository.py
---

# Me lists

## Overview

Four lists hold a person's activity in one tenant: favorites, recent assets, search history and
saved searches. Each list is a set of rows in the person's tenant partition, listed newest first.
Each route reads the person and the tenant from the request context, so a person reaches only the
person's own rows. Row layouts are in the [data model](overview.md#data-model).

## Rules and behaviour

### Favorites

- **Add.** `POST /me/favorites` takes `itemId` (1 to 100 characters), `itemType` and optional
  `metadata` with a `note` and a list of `tags`. The service trims and lower-cases `itemType`, and
  accepts `asset`, `collection`, `workflow`, `entity` and `search`.
- The service writes the favorite row and its marker in one transaction. The transaction is
  conditioned on neither row existing, so two concurrent adds of one item cannot both succeed. The
  loser receives `409 DUPLICATE_FAVORITE` with the message "This item is already in your
  favorites." A successful add answers `201` and publishes `FavoriteAdded`.
- **List.** `GET /me/favorites` returns the person's favorites newest first. `itemType` filters by
  type, `pageSize` is 1 to 100 with a default of 50, and `cursor` continues a previous page. Because
  the type filter runs after the read, the service reads up to 10 index pages to fill one page and
  resumes the cursor from the last row it returned. A cursor must name the caller's own partition and
  a favorite row, or the request fails with `400 VALIDATION_ERROR`.
- **Look up.** `GET /me/favorites?itemType=&itemIds=` answers which of the named items are favorites.
  `itemIds` is comma-separated or repeated, holds at most 100 distinct, non-blank identifiers after the comma-separated values are split, needs `itemType`, and
  cannot be combined with `cursor`. The service reads the markers with one strongly consistent
  `BatchGetItem`, so the cost does not depend on how many favorites the person has. It removes
  blank and repeated identifiers, answers in the order asked, and returns no pagination. It retries
  unprocessed keys up to 5 attempts with a delay of `min(0.05 × 2^attempt, 0.5)` seconds. If keys
  remain, the request fails with `429 RATE_LIMITED` instead of reporting those items as not favorites.
- In an item lookup, a marker without `added_at` takes the time from the favorite's sort key, and a
  marker without `favorite_id` returns the favorite's sort key as `favoriteId`.
- **Remove.** `DELETE /me/favorites/{item_type}/{item_id}` reads the marker with a strongly consistent
  read. If there is none, the answer is `404 NOT_FOUND`. Otherwise one transaction deletes the
  marker and the favorite row. The marker delete is conditioned on the marker still naming the row
  that was read, so a concurrent remove and re-add cannot delete the new favorite. A failed
  condition answers `404 NOT_FOUND`. A success answers `204` and publishes `FavoriteRemoved`.
- The `itemType` of a list, lookup or remove request is used as given. It is not lower-cased or checked
  against the accepted types.

### Recent assets

- **Record.** `POST /me/recent-assets` takes `assetId` (1 to 100 characters), `action` (`viewed` or
  `edited`, default `viewed`), `name` (up to 255 characters) and `assetType` (up to 50 characters). The
  row is keyed by the asset, so touching an asset again updates its `action` and `viewed_at` in
  place. `name` and `assetType` overwrite the stored snapshot only when the request supplies a
  non-empty value. The answer is `201`.
- **Cap.** Each person keeps at most 50 recent assets per tenant. After the write of a new asset, the
  service reads all recent rows and deletes the oldest beyond 50. A failed trim is logged and does
  not fail the request. Touching an asset already in the list skips the trim.
- **List.** `GET /me/recent-assets` reads all rows, sorts by `viewed_at` descending and returns the
  first `pageSize` (1 to 50, default 20). It has no cursor and always reports no further page.
- **Remove one.** `DELETE /me/recent-assets/{asset_id}` answers `204` whether or not the row existed,
  so a client can prune entries for deleted assets without handling an error.
- **Clear.** `DELETE /me/recent-assets` deletes every row and answers `204`. It publishes
  `RecentAssetsCleared` with `removed_count` only when it removed at least one row.
- Thumbnails are not stored. The client resolves them from the asset.

### Search history

- **Record.** `POST /me/search/history` takes `query` (at most 500 characters, not blank), and
  optional `profileId` (up to 100 characters), `resultCount` (0 or more) and `filters`. Every call
  adds a row, so running one query twice creates two entries. The query is stored as typed. The
  row carries `ttl`, 90 days after the write. The answer is `201`.
- **List.** `GET /me/search/history` returns entries newest first, `pageSize` 1 to 100 with a
  default of 25. The service skips rows whose `ttl` has passed, because DynamoDB removes them
  later, and keeps reading until the page is full or the history ends. The cursor is the key of the
  last returned entry.
- **Remove one.** `DELETE /me/search/history/{history_id}` deletes the row when it exists and
  answers `204`. Otherwise it answers `404 NOT_FOUND` with the message "That search history entry
  does not exist."
- **Clear.** `DELETE /me/search/history` deletes all rows in batches. A failure during the clear is an
  error response, so a partial clear is never reported as success. Repeating the request is safe.

### Saved searches

- **Create.** `POST /me/saved-searches` takes `name` (1 to 120 characters), `query` (at most 500
  characters, not blank) and optional `profileId` and `filters`. The answer is `201`. Saved searches
  are personal. There is no sharing and no update route.
- **List.** `GET /me/saved-searches` returns them newest first, `pageSize` 1 to 100 with a default of
  50. Each request reads one index page and returns the `LastEvaluatedKey` as the cursor.
- **Delete.** `DELETE /me/saved-searches/{saved_search_id}` answers `204`, or `404 NOT_FOUND` with
  the message "That saved search does not exist."

### Filters

`filters` holds the facet selections of a search so that an entry or a saved search replays
exactly. It is an object whose JSON form is at most 8 KiB (8,192 bytes). Numbers with a fraction are
stored as decimals. A number that is not finite is rejected with `400 VALIDATION_ERROR`.

## Interfaces

| Interface | Reference |
|---|---|
| `/me/favorites`, `/me/recent-assets`, `/me/search/history`, `/me/saved-searches` | [API](api.md) |
| `FavoriteAdded`, `FavoriteRemoved`, `RecentAssetsCleared` | [Events](events.md) |
| Search history and saved searches publish no event | [Events](events.md) |

Lists return the standard paginated envelope: `data.items` and `data.pagination` with `nextCursor`,
`hasMore` and `pageSize`. Response fields use camelCase.

## Errors

| Status | Code | Condition |
|---|---|---|
| 400 | `BAD_REQUEST` | A body violates a rule: an unknown `itemType` or `action`, a blank or over-long `query`, an over-long `name`, or `filters` over 8 KiB. |
| 400 | `INVALID_JSON` | The request body is not valid JSON. |
| 400 | `VALIDATION_ERROR` | `itemIds` has more than 100 distinct identifiers or lacks `itemType`; `itemIds` is combined with `cursor`; a cursor is invalid; a number is not finite. |
| 401 | `UNAUTHORIZED` | The request context has no tenant. |
| 403 | `FORBIDDEN` | The caller is not a user principal. |
| 404 | `NOT_FOUND` | The favorite, search history entry or saved search does not exist. |
| 409 | `DUPLICATE_FAVORITE` | The item is already a favorite. |
| 429 | `RATE_LIMITED` | DynamoDB throttled the request, or a favorite lookup left keys unprocessed after 5 attempts. |

Read errors from DynamoDB are returned as error responses and never as an empty list. A `pageSize`
outside the stated range fails Powertools request validation before the handler runs. The response
is the framework's own validation error (status 422), not the standard error envelope.

## Limits

| Limit | Value |
|---|---|
| Recent assets per person and tenant | 50 |
| Item identifiers in one favorite lookup | 100 distinct, non-blank |
| Favorite `itemId` | 100 characters |
| Recent asset `assetId` | 100 characters |
| Favorite `metadata` (`note`, `tags`) | No length or count bound |
| Index pages read to fill one filtered favorites page | 10 |
| Search history retention | 90 days |
| Query text | 500 characters |
| Saved search name | 120 characters |
| Filter selections of one search | 8 KiB |
| `profileId` | 100 characters |

A page that is exactly full can carry a cursor whose next page is empty, so `hasMore` can be true for
the last page of favorites, search history and saved searches.

Favorites, search history within its retention and saved searches have no per-person count cap.

## Related

- [Overview](overview.md)
- [Settings](settings.md)
- [API](api.md)
- [Events](events.md)
