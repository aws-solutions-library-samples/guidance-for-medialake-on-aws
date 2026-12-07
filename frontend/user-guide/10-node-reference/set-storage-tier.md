# Set Storage Tier

`set-storage-tier` · latest **1.0.0** · runs as `lambda`

> Moves the run's assets or representations to a storage tier (online, nearline, offline) or an exact S3 class through the asset service's bulk placement request.

Moves the run's assets or representations to another **storage tier** (`online`, `nearline`,
`offline`) or, behind the advanced option, to an exact S3 **storage class**. "Move the master
offline 90 days after ingest" becomes a pipeline rather than a runbook.

The node asks the asset service's bulk placement route (`POST /assets/bulk/tier`) **as the
service identity**: a scheduled run has nobody who clicked, and `assets:tier` is in the
`pipeline-node` ceiling. The bulk `requestId` is derived from the execution and step, so a
retried step gets the same bulk back instead of queueing the placement twice.

Items come from `items` (a `{{…}}` reference to a batch's `produced` list or a
`representations[]` output), else from the upstream payload: `params.batch.produced`,
`representations`, or the trigger's own asset. `purposes` filters entries that carry purposes.
For an item that names only an asset, the source representations move by default; turn on
`include_derived` to move proxies, thumbnails and sprites too.

Every item gets an outcome from the service — `queued`, `already_in_class` or `refused` with
a reason (`TIERING_NOT_ENABLED`, `CONNECTOR_READ_ONLY`, `TIER_CHANGE_CONFLICT`, …). The node
reports them on its `placement` output (`refused[]`, `refused_count`) and continues;
`fail_on_refused` fails the step instead. `dry_run` previews without queueing.

Colder moves are carried out by the connector's Media Lake-managed lifecycle rule within about
a day (the connector must have opted in); warmer moves restore and copy the object in place.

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
| `items` | Items | `json` | either |  |  | What to move: a {{...}} reference to a batch's produced list or a representations[] output. Leave empty to read params.batch.produced, representations, or the trigger's asset from the upstream payload. |
| `tier` | Storage Tier | `select` | config | `offline` |  | Where the bytes should sit. The connector maps each tier to an S3 class (defaults: STANDARD, GLACIER_IR, DEEP_ARCHIVE). Leave empty to name an exact class instead. |
| `storage_class` | Storage Class (advanced) | `select` | config |  |  | An exact S3 storage class instead of a tier. When set, the tier is ignored. |
| `include_derived` | Include Derived Representations | `boolean` | config | `false` |  | For items naming only an asset: move every representation, not just the sources (proxies, thumbnails and sprites stay where they are by default). |
| `purposes` | Purposes | `multiselect` | config | `[]` |  | Keep only items carrying one of these purposes (entries without purposes are kept). Empty keeps everything. |
| `fail_on_refused` | Fail When Any Item Is Refused | `boolean` | config | `false` |  | Fail the step when the service refused any item (the default reports them and continues). |
| `dry_run` | Preview Only | `boolean` | config | `false` |  | Decide every item and report the outcomes without queueing anything. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Moves the run's assets or representations to a storage tier (online, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
