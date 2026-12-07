# Files

- [Nodes API](api.md) - Every HTTP route of the Nodes service, with its inputs, response and a request example, generated from the route handlers.
- [Nodes architecture](architecture.md) - The components of the Nodes service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Node blocks](blocks.md) - How the Nodes service stores, derives, saves, updates and deletes blocks, the named subgraphs that a pipeline author places on the canvas as one unit.
- [Nodes catalog](catalog.md) - How the Nodes service stores node definitions and versions, derives configuration schemas, lists and searches nodes, validates configuration, reports updates and retires versions.
- [Nodes events](events.md) - The events the Nodes service publishes, when each is published, how they are delivered, and which services consume them.
- [Nodes](overview.md) - The Nodes service is the catalog of pipeline nodes, their versions, presets and blocks, and the service that validates node configuration and reports available updates.
- [Node presets](presets.md) - How the Nodes service stores, versions, searches and governs node presets of the system, platform and tenant origins.
- [Nodes catalog seeding](seeding.md) - How the catalog seeder loads shipped nodes, presets, blocks and retirements into the Nodes service, when it runs, and what fails a deploy.
