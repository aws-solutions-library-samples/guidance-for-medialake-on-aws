# TAMS Webhook Pipeline

The catalogue path of a TAMS connector's watched sources. The connector translates the store's catalogue deliveries (flows and Sources created, updated or deleted, segments deleted) and its own observations into one event per watched source on the event bus; this pipeline runs on those events, the same in webhook and poll mode. It names no connector, so one install serves every TAMS connector the tenant has.

Two triggers start it, both ordered (one run at a time per watched source, in order, on the pipeline's FIFO queue) with `supersede_waiting`:

- `catalogue`: `TamsFlowCreated`, `TamsFlowUpdated`, `TamsFlowDeleted`, `TamsSourceCreated`, `TamsSourceUpdated`, `TamsSourceDeleted`, `TamsSourceWatched` and `TamsRenditionsRefreshDue`.
- `segments_deleted`: `TamsFlowSegmentsDeleted` with `available_from_moved` true.

`route` branches on `origin.triggeredBy`. A segments deletion goes to `availability` (Live Source Availability), which writes where the source's stored media now starts onto its timeline and onto the derived assets that lost media and have no store Source of their own. Every other event goes to `refresh` (Source Renditions Refresh), which reads the watched Source whole and writes its renditions on the source asset; a read that is not complete writes nothing.

Each node declares 3 attempts at 30 seconds with backoff 2, which is also the pipelines service's default.

Installs with the Default TAMS Pipeline as the TAMS Default Pipelines package. Not installed by default.
