# Set Storage Tier

`set-storage-tier` · latest **1.0.0** · runs as `lambda`

Moves picked files to a storage tier or S3 class.

> Moves the run's assets or representations to a storage tier (online, nearline, offline) or an exact S3 class through the asset service's bulk placement request.

Moves the run's assets or representations to another **storage tier** (`online`, `nearline`,
`offline`) or, behind the advanced option, to an exact S3 **storage class**. "Move the master
offline 90 days after ingest" becomes a pipeline rather than a runbook.

The node asks the asset service's bulk placement route (`POST /assets/bulk/tier`) **as the
service identity**: a scheduled run has nobody who clicked, and `assets:tier` is in the
`pipeline-node` ceiling. The bulk `requestId` is derived from the execution and step, so a
retried step gets the same bulk back instead of queueing the placement twice.

### Which files

The four shared settings pick the files: `items` (empty reads the previous step's output),
`scope` (`asset` or `representations`), `purposes` and `representation_ids` (exact ids, win
over `purposes`). The default is scope `representations` with the source file (`source/original`,
built into the node, not a setting). A `purposes` you set beats an item's own file; an item's
file beats the built-in default, so
a default run touches only the source file. With scope `asset` every file of the asset moves,
proxies included, sent as explicit representation entries. Scope `representations` that
matches nothing fails the step; it is never read as "all".

No item vanishes: `item_count` is always `queued` + `already_in_class` + `already_readable` +
`pending` + `refused_count`.

- A real run answers the bulk only, not each item: a worker decides each item later. The
  node reads the bulk's counts by item status. `pending` is taken and not decided yet;
  `queued` includes items a reused bulk already `completed`; its `failed` and `stalled` items
  count in `refused_count`. A real run's service-side refusals are a count only: read them in
  full from `GET /assets/bulk/tier/{bulk_id}`.
- A dry run answers each item: `queued`, `already_in_class`, `already_readable` (never a
  refusal) or `refused` with a reason (`TIERING_NOT_ENABLED`, `CONNECTOR_READ_ONLY`, …). An
  item the dry run leaves out is refused with `NO_OUTCOME`.
- An item whose representation is not on its asset is refused with
  `REPRESENTATION_NOT_ON_ASSET` and not sent.

`refused[]` lists the refusals the node can name (its own and a dry run's). The node
continues; `fail_on_refused` fails the step when `refused_count` is not zero. On a real run it
sees only the node's own refusals and what a reused bulk has already decided; the service
decides the rest later. `dry_run`
previews without queueing.

Colder moves are carried out by the connector's Media Lake-managed lifecycle rule within about
a day (the connector must have opted in); warmer moves restore and copy the object in place.

Related nodes: [Request Download](../request-download/README.md) and
[Retrieve Offline Media](../retrieve-offline-media/README.md). To mark an asset active, archived or trashed,
see [Set Asset State](../set-asset-state/README.md): asset state and storage tier are two
different things.

### No items

With `fail_when_empty` on (the default), no targets fails the step. Off, the step succeeds with zero counts and no `bulk_id` and nothing is changed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | A batch-settled-trigger output (params.batch.produced), a representations[] output, or a trigger payload naming the asset to move. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `placement` |  | The bulk placement request the service accepted, with per-item outcomes. |
| `failure` |  | Emitted when the request is refused as a whole, or when fail_on_refused is on and any item was refused. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `items` | Items | `json` | either |  | Assets or representations to act on. Empty reads the previous step's output. | Assets or representations to act on. Empty reads the previous step's output. |
| `scope` | Act On | `select` | config | `representations` | Act on whole assets or on picked representations. | Act on whole assets or on picked representations. |
| `purposes` | Purposes | `representation_type` | config |  | Keep representations with one of these purposes. | Keep representations with one of these purposes. |
| `representation_ids` | Representation IDs | `array` | either |  | Exact representation ids. Wins over purposes. | Exact representation ids. Wins over purposes. |
| `tier` | Storage Tier | `select` | config | `offline` |  | Where the bytes should sit. The connector maps each tier to an S3 class (defaults: STANDARD, GLACIER_IR, DEEP_ARCHIVE). Leave empty to name an exact class instead. |
| `storage_class` | Storage Class (advanced) | `select` | config |  |  | An exact S3 storage class instead of a tier. When set, the tier is ignored. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` |  | Fail the step when the service refused any item (the default reports them and continues). |
| `dry_run` | Preview Only | `boolean` | config | `false` |  | Decide every item and report the outcomes without queueing anything. |
| `fail_when_empty` | Fail When No Items | `boolean` | config | `true` |  | Fail the step when no items are given (the default). Off: the step succeeds with an empty items list, zero counts and nothing changed. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Moves the run's assets or representations to a storage tier (online, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
