---
type: Domain Topic
title: Assets identifiers and producer-owned relationship sets
description: How the Assets service stores the names other systems use for an asset, looks assets up by them, and lets a producer own a set of an asset's relationship edges.
status: draft
owners:
- media-platform
sources:
- id: asset-identifiers
  title: backend/src/assets/domain/asset_identifiers.py
  resource: ../../../backend/src/assets/domain/asset_identifiers.py
- id: manage-identifiers
  title: backend/src/assets/api/routes/manage_identifiers.py
  resource: ../../../backend/src/assets/api/routes/manage_identifiers.py
- id: relationship-sets
  title: backend/src/assets/domain/relationship_sets.py
  resource: ../../../backend/src/assets/domain/relationship_sets.py
- id: manage-relationship-sets
  title: backend/src/assets/api/routes/manage_relationship_sets.py
  resource: ../../../backend/src/assets/api/routes/manage_relationship_sets.py
- id: assets-keys
  title: backend/src/assets/infra/keys.py
  resource: ../../../backend/src/assets/infra/keys.py
- id: registration-service
  title: backend/src/assets/domain/registration_service.py
  resource: ../../../backend/src/assets/domain/registration_service.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
---

# Assets identifiers and producer-owned relationship sets

## Overview

An asset carries the names other systems call it by: its file name, a clip name, a reel, a tape or an
OMC identifier. The service keeps them as rows of their own, because a search projection filters to
profile-exposed fields and lags writes. A producer such as an edit decision list reader can also own
the set of one relationship type on an asset, so that a new run replaces its previous edges and leaves
every other edge alone.

## Rules and behaviour

### Identifiers

Each (asset, scope, value) has two rows:

- the pointer `TENANT#{tenant}#IDENTPTR#{scope}#{normalised}` with sort key `ASSET#{assetId}`, which a
  lookup queries. One partition holds one value and one item per asset that carries it;
- the mirror `IDENT#{scope}#{normalised}` in the asset's own partition, which a replace diffs against and
  a purge deletes from.

Values compare in normalised form: trimmed, case-folded and with inner whitespace collapsed. Both rows
keep the value as written. A scope is a lowercase token that matches `^[a-z0-9][a-z0-9._-]{0,62}$`.

- Registration writes `filename`, the basename of the storage URI, and `clip-name`, the basename without
  its last extension. It writes them inside the transaction that mints the asset. Assets registered
  earlier carry neither, and nothing backfills them.
- `GET` `/assets/{assetId}/identifiers` returns every scope's values as written.
- `PUT` `/assets/{assetId}/identifiers` with `{"identifiers": {scope: [values]}}` makes each named scope
  exactly the values given, an empty list clears the scope, and leaves other scopes alone. Each pointer
  and its mirror are written or deleted in one transaction, 50 pairs per `TransactWriteItems`.
- `POST` `/assets/identifiers/lookup` with `{scope, values}` returns, for each value, the live assets
  that carry it. It answers under the spelling the service received, with request strings stripped.
  Trashed assets are left out. It runs one query per distinct normalised value.
  `AssetAccessor.lookup_identifiers` maps answers back to the caller's own spelling.

Mirrors (`entity_type` `asset_identifier`) are excluded from the asset tree. A permanent delete removes
each mirror's pointer with it, so a purged asset stops answering lookups.

The authorizer fetches attributes of the row that the first path segment after `assets` names. The
lookup route has the literal segment `identifiers`, which is registered as an `assets` collection
literal, so the route is not mistaken for an asset id ([Auth authorizer](../auth/authorizer.md)).

### Relationship sets

`PUT` `/assets/{assetId}/relationship-sets` with `{type, producer, edges}` makes the asset's edges of
`type` from `producer` exactly `edges`. New edges are created, edges whose metadata changed are
rewritten, unchanged edges are left alone and the rest are removed. Stored `Decimal` values compare as
the numbers they are. Edges from other producers and hand-made edges are never touched.

An edge's id is `rel_` followed by the first 32 characters of the SHA-256 of tenant, type, source,
target and producer, so a repeat of the same document changes nothing. The rules are:

- the type must be a multi-instance type, because a single-instance type has a claim row;
- one edge per target;
- the source must be live, every target must exist outside the trash, and an asset cannot relate to
  itself;
- for `DERIVED_FROM`, each `metadata.events[]` entry must be an `EditEvent` with an event, a track, an
  `editType`, a `recordRange` and a `sourceRange` in milliseconds, and an optional speed.

Writes are one batch with no claim rows. A request that fails part way is finished by its retry, which
diffs against what landed.

Set edges carry a `producer` attribute and are excluded from the asset tree that
`GET` `/assets/{assetId}` returns. `GET` `/assets/{assetId}/relationships` lists them. Each listed edge
carries its `relationshipId`, its `producer` when it has one, and `counterpartName`. The counterpart name
is the `title` of the asset at the other end for the direction read, from one batched read, and is absent
when that asset does not exist. The Related tab names a row by the edge's own `metadata.title` or
`label` first, then by `counterpartName`, and only then by the id. It never uses a producer's `clipName`,
because that names the edge's source.

### Events

A create publishes `AssetRelationshipAdded` and a removal publishes `AssetRelationshipRemoved`. A
rewrite publishes nothing, because the graph projection keys on the unchanged id and reads only identity
and endpoints. A create's event carries the edge's metadata only when it fits 32,000 bytes
(`EVENT_METADATA_BUDGET`). Beyond that, `events` is replaced by `eventCount` and `metadataTruncated` is
`true`, because an event dropped at the EventBridge entry limit would never be announced again.

The two events name `source_asset_id` and `target_asset_id`, and never `asset_id`. The indexer's
`process_event` maps them to their source asset, whose document lists its links. A `VERSION_OF` edge also
rebuilds its target, because that asset's `is_latest_version` is read from its incoming `VERSION_OF` edges.

### Producers and permissions

The `edl-parse` node is the producer, with the producer name `edl:` and the EDL asset's id. It uses
`AssetAccessor.lookup_identifiers`, `put_identifiers` and `put_relationship_set` in
`medialake_node_core/assets.py`. The identifier reads and the lookup need `assets:read`. The two `PUT`
routes need `assets:update`. A set retires only its own producer's edges, so it needs no `assets:delete`.

The `build-clip-list` node reads identifiers the other way, with `AssetAccessor.get_identifiers`
(`GET /assets/{id}/identifiers`). A clip is named by its asset's `clip-name`, else by its `filename`
without the extension, and carries the asset's `reel` when the asset has exactly one. `write-edl` writes
those names into a CMX3600 list, so a list written from a collection is found again by `edl-parse`
through the same identifiers.

## Interfaces

| Route | Permission |
|---|---|
| `GET` `/assets/{assetId}/identifiers` | `assets:read` |
| `PUT` `/assets/{assetId}/identifiers` | `assets:update` |
| `POST` `/assets/identifiers/lookup` | `assets:read` |
| `PUT` `/assets/{assetId}/relationship-sets` | `assets:update` |

The full request and response shapes are in the [API](api.md) reference.

## Limits

| Limit | Value |
|---|---|
| Values per lookup request | 500 |
| Values per identifier scope | 20 |
| Length of an identifier value | 512 characters |
| Edges per relationship set request | 500 |
| Pairs per identifier write transaction | 50 |
| Event metadata budget | 32,000 bytes |

## Related

- [Overview](overview.md)
- [Lifecycle](lifecycle.md)
- [Events](events.md)
- [Templates: OMC Narrative Package](../templates/omc-narrative-package.md)
