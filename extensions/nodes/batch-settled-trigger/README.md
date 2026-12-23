# Batch Settled Trigger

Starts the pipeline **once per batch**, when every run of the batch has reached a terminal
state. A batch is the set of runs one Asset Bin action started (a run group: one run per
selected asset, segment or entity). "Done" means every run succeeded, failed, or never
started; the trigger fires then and not before, so a step after it sees the whole set.

The run it starts acts on all the members (`subjects[]`) and carries the batch under
`params.batch`: counts, per-member outcomes, and `produced[]` — every asset and
representation the member runs registered, which is what `request-download` zips. With no
`purposes` set on `request-download` (the shipped template sets none), an entry that names a
representation downloads that file at its produced version, and a bare entry takes the
entry's own purposes. A `purposes` set on the node would beat the entries. The
initiator (`origin.triggeredBy`) is the user who started the batch, so permission-gated
steps run as them, within the scopes they held when the batch was created.

Filter by `source_pipelines` to react to one pipeline's batches (the usual case: the
social-reframe pipeline's batches become one download). An empty filter reacts to every
pipeline's batches, including this pipeline's own if it is run from the Bin.

A later stage of batch settlement adds `upload_batch` (a set of uploads completing); the
`batch_kinds` option is already declared so a pipeline can opt in without a new trigger.
