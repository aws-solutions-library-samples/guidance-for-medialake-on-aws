# Get Asset

`get-asset` · latest **1.0.0** · runs as `lambda`

Reads assets and passes their details to the next step.

> Reads assets from the asset service: name, type, lifecycle state, revision, and optionally metadata, representations, relationships and storage. Up to 100 assets a step.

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

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with empty `assets`, `items` and `missing` and nothing is changed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | A batch's produced list, a representations[] output, or a trigger payload naming the asset. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `asset` |  | The assets read and their details. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `asset` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `include` | Include | `multiselect` | config | `["metadata", "representations"]` | What to read besides name, type, state and revision. | What to read besides the base details: metadata, representations, relationships, lifecycle, storage. |
| `namespaces` | Metadata Namespaces | `array` | config |  | Keep only these metadata namespaces. Empty keeps all. | Keep only these metadata namespaces. Empty keeps every namespace. |
| `fail_when_missing` | Fail When Missing | `boolean` | config | `false` | Fail the step when an asset or picked representation is gone. | Fail the step when an asset or a picked representation does not exist. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-12-21 | feature | Initial release. Reads assets and their details for the next step. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
