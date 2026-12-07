# Files

- [Indexes API](api.md) - Every HTTP route of the Indexes service, with its inputs, response and a request example, generated from the route handlers.
- [Indexes architecture](architecture.md) - The components of the Indexes service, what triggers each function, the stores it uses, and code-derived structural facts.
- [Per-tenant content indexes](content-indexes.md) - How the Indexes service creates, maps, announces and erases each tenant's assets, entities and vectors indexes, and how it lists them beside the registry records.
- [Indexes events](events.md) - The events the Indexes service publishes and consumes, how they are delivered, and which defined events no code publishes.
- [Indexes](overview.md) - The Indexes service keeps the registry of search indexes, vector indexes and vector routes, provisions the physical indexes, and is the single path for writing and querying embedding vectors.
- [Search indexes](search-indexes.md) - How the Indexes service records a search index, provisions and removes its physical index asynchronously, and moves it between lifecycle statuses.
- [Vector data](vector-data.md) - How the Indexes service writes, deletes and queries embedding vectors through a route alias, how it validates a batch, and how tenants are kept apart in a shared index.
- [Vector indexes](vector-indexes.md) - How the Indexes service declares, names, revises and retires vector indexes, the vocabularies that classify them, and the system declarations seeded at deploy time.
- [Vector routes](vector-routes.md) - How the Indexes service maps a logical alias or selector onto physical vector indexes, resolves a selector to one route, and repoints a route without changing its callers.
