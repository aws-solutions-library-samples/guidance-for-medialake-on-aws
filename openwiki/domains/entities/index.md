# Files

- [Entities Activity, event outbox and relay](activity.md) - How every entity write records an Activity row and its domain events in one transaction, how the relay delivers them, and how the Activity read route filters and pages.
- [Entities API](api.md) - Every HTTP route of the Entities service, with its inputs, response and a request example, generated from the route handlers.
- [Entities architecture](architecture.md) - The components of the Entities service, what triggers each worker, the stores it uses, its alarms and code-derived structural facts.
- [Entities browse, search and read plane](browse.md) - How entity lists, search, facets and field filters are served from the search projection, how the page read plane and the type catalogs are projected, and how semantic search works.
- [Entities data model](data-model.md) - The records the Entities service stores in its three DynamoDB tables, their keys, the sparse indexes, and the stores that project them.
- [Entities events](events.md) - The events the Entities service publishes and consumes, how they are delivered, and which worker reacts to each.
- [Entities graph and vector projections](graph.md) - How the entity graph in Neptune is synchronised and traversed, how identity resolution proposes merges, how lineage events are projected, and what the graph read route returns.
- [Entities person identity, faces and evidence](identity.md) - How the service stores face vectors and evidence bindings, identifies a probe, mints identities from unattended runs, resolves observed people, and keeps appearance rollups.
- [Entities identity states, merge, Trash, purge and erasure](lifecycle.md) - The identity state machines of an entity, merge and its redirects, the Trash and restore flow, and the purge saga that erases an entity and its projections.
- [Entities metadata, location and key art](metadata.md) - How entity metadata is validated and versioned, how the location edit, place lookup and map proxy work, and how curated key art is stored and resolved.
- [Entities](overview.md) - The Entities service records the people, places and other things that media is about, how they relate to each other and to assets, and the identity evidence that ties them to what appears on screen.
- [Entity views](views.md) - The entity-views API for authoring, publishing, resolving and re-validating the view definitions that shape how an entity type's page renders.
- [Entities writes, links and batches](writes.md) - How entity writes are validated, committed and made idempotent, including create, update, typed links, the primary asset, the batch API and pipeline write authority.
