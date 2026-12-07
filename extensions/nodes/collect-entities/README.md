# Collect Entities

Walks a list of analysis items and find-or-creates every DISTINCT entity they refer to, once, before any fan-out — then emits a lookup map keyed by external id and by name. Deduplication happens inside a single invocation, which is what a per-item loop cannot do: entity search is eventually consistent, so two concurrent iterations needing the same topic both miss and both create it. Driven entirely by a declared mapping (like load-output's field mapping), so the same node serves interviews, stories or any other list by configuration, never code. Run this BEFORE map-items and let the per-item step create only its own root entity.

## Memory across runs (optional pipeline state)

The node can remember the names it resolved in the pipeline-state document of its `names` slot, so a later run of the same state group answers them without searching again. The slot is optional: the node uses it only when the pipeline keeps state with the pipeline scope enabled (the canvas **State** button, **Keep state for this pipeline**). That is recommended for live-source pipelines that run the node once per transcript window. A pipeline that keeps no state, such as a whole-asset pipeline, can place the node as is; it then resolves every name afresh and keeps no memory.

## Writes, retries and failures

Entity creates (one batch) and links (a second batch) are sent through `POST /entities/batch`. You never type a `batchId`,
`expectedVersion` or `$ref`: the node chunks at 100 operations, derives each `batchId` from the
run, this step and the chunk number, and carries the pipeline run as provenance, so Activity on
each entity shows the run and step that wrote it.

**24-hour replay window.** Re-running the same pipeline run (a redrive or a Step Functions retry)
replays what the service already applied instead of writing it again, and reports those links as
existing. The service remembers this for 24 hours. After that there is no replay guarantee.

**Status.** If every operation is applied or replayed the node succeeds. Operations the service
did not get to are resubmitted automatically (up to three requests per chunk) and only those are
sent again. If any operation is rejected, or some are still not attempted after the resubmits,
the node fails and the error lists every problem operation: ref, operation, entity, status, code
and a plain-language cause.

## Replaced by Resolve Entities

Resolve Entities is this node under a clearer name, with identity keys (one entity per identity across assets, runs and parallel steps), a resolution policy per spec (people are reused only when a corroborating field agrees) and an outcome flag on every record. It takes the same `collect` specs. Collect Entities keeps working and is not retired.
