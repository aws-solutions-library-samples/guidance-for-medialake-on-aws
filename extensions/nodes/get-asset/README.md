# Get Asset

Reads assets from the asset service and hands their details to the next step.

Every asset returns `asset_id`, `name`, `media_type`, `lifecycle_state` and `rev`. `include` adds
`metadata` (optionally cut to some `namespaces`), `representations`, `relationships`, `lifecycle`
and `storage`. A trashed asset is read like any other and reports `lifecycle_state: trashed`.

Assets are picked like on every asset node: `scope: asset` reads whole assets; `scope:
representations` keeps only the picked representations, by id or by purpose, and `items` lists
them. Picking that matches nothing fails the step. The same asset named twice is read once.

An asset the service does not hold is listed under `missing`; `fail_when_missing` fails the step
instead. Under `scope: representations` a deleted asset always fails the step, because the
representations cannot be picked without it. The step reads at most 100 assets and fails when
given more. Metadata and storage are separate service calls, so each adds one call per asset.

## No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with empty `assets`, `items` and `missing` and nothing is changed.
