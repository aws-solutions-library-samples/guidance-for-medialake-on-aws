# Files

- [Box connector](box.md) - How a Box connector copies the files of chosen Box folders into an S3 connector's bucket, keeps the copy in step with Box, reports what only Box knows to the asset, and what the platform checks when one is created or a folder is watched.
- [Connectors API](api.md) - Every HTTP route of the Connectors service, with its inputs, response and a request example, generated from the route handlers.
- [Connectors architecture](architecture.md) - The components of the Connectors service, what triggers each function, the stores and queues it uses, and code-derived structural facts.
- [Connectors events](events.md) - The events the Connectors service and its Workers publish, the events and triggers it consumes, and how each is delivered.
- [Connector Explorer and Debug Console](explorer.md) - How operators browse a connected bucket, see whether an object registered, edit a connector's prefix lists, and trace one object's ingestion or the Worker's recent invocations.
- [Connector health and monitoring](health.md) - How the Connectors service scores connector health, samples queue depths, verifies delivery configuration on a schedule, and turns alarms into connector status.
- [Connector ingest](ingest.md) - How the S3 connector Worker turns a storage event into an asset registration, how it handles refusals and failures, and how first-part intake registers an upload before it completes.
- [Connector lifecycle](lifecycle.md) - How a connector record is created, changed, paused, resumed and deleted, how its storage identity is protected, and how each change reaches other services as an event.
- [Connectors](overview.md) - The Connectors service watches customer storage, provisions a Worker per connector, registers new objects with the Assets service, and reports connector health.
- [Connector provisioning](provisioning.md) - How the Connectors service builds and removes the AWS resources of a connector, in this account or a satellite, and how the role boundary caps each Worker.
- [Connector event routing](routing.md) - How a bucket's S3 events reach a connector's queue through an EventBridge rule or EventsV2 subscribers, and how routes are re-filtered when the event pattern changes.
- [Connector sync](sync.md) - How a full sync lists a connector's bucket with S3 Batch Operations, feeds the objects through a shared queue and consumer, records failures, and reports progress.
- [Connector storage tiering](tiering.md) - How a connector opts into Media Lake-managed lifecycle rules, and how the Worker tags, copies, restores and retrieves objects on the Assets service's command.
- [Connector Worker versions and version retention](versions.md) - How Worker versions are built, published, upgraded and rolled back, and how a connector decides how many source versions of each asset the catalog keeps.
