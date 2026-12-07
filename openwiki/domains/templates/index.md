# Files

- [Templates API](api.md) - Every HTTP route of the Templates service, with its inputs, response and a request example, generated from the route handlers.
- [Templates architecture](architecture.md) - The components of the Templates service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Templates catalog](catalog.md) - How the catalog is stored and browsed, how availability and environment gates decide what a tenant sees and can install, and how update availability is answered.
- [Templates events](events.md) - The events the Templates service publishes and consumes, and how they are delivered.
- [Templates hydration and the shipped library](hydration.md) - How deploy-time hydration installs shipped content into tenants, which entries are selected, how the reconciliation sweep works, and how shipped content is kept consistent.
- [Templates imports](imports.md) - How an import is previewed, planned, executed by the state machines through the destination services, and recovered by retry, cancel, reactivation and rollback.
- [Templates installations](installations.md) - How installations and shared installed resources record what a tenant runs, how an install resolves against them, how upgrade and uninstall reconcile with tenant edits, and how lineage and tenant erasure work.
- [Templates](overview.md) - The Templates service holds the catalog of shipped and authored templates and installs them into tenants through the owning services.
- [Templates publishing and authoring](publishing.md) - How packages and standalone resources are published as immutable releases, and how internal templates are authored, versioned and retired.
