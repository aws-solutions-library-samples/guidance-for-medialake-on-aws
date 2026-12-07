# search_assets request

- `q`: free text, for example `sunset` or `q4 launch`. Empty or absent returns everything, newest first.
- `types`: `["asset", "segment"]` for media and the moments inside it, `["entity"]` for people, places and organisations by name. Omit for every kind.
- `filters`, keyed by the search profile's field ids (`asset.assetType`, not `assetType`):
  - `values`: exact matches, always a list: `{"asset.assetType": ["Video"]}`.
  - `ranges`: `{"asset.createdAt": {"gte": "2025-01-01"}}`, with `gte` and `lte`.
  - `presence`: `exists` or `missing`: `{"fld-system-asset-base-tags": "missing"}` finds assets with no tags.
  - `entities`: `{"ids": ["entity-1234"]}` or `{"typeIds": ["person"]}` narrows media to assets linked to those entities. Use the ids an entity search returned, never a name. Whether and how it narrows is the profile's choice; `searchPlan.entityFilter` says what applied. For assets or moments where several entities appear together, use the graph-search skill instead.
- Only `values`, `ranges`, `presence` and `entities` are accepted under `filters`; anything else is a 400. A `types` list naming no kind the profile searches is a 400 naming the kinds it does search.
- `sort`: `relevance`, `createdAt` or `updatedAt`; `order` sets the direction.
- `pageSize`: send 5, at most 10. `cursor`: from a previous response; never build one.

A field the profile does not expose comes back in the response's `searchPlan.degradations`. To narrow a search, change `filters` rather than repeating the same `q`. Stop after three open-ended searches; looking up assets the user named, one search per name, does not count.
