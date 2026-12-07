# Set Storage Tier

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
