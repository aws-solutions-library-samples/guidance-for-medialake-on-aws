# Files

- [Collections actions](actions.md) - How a collection type configures actions in the toolbar, item menu and bulk bar, and how running an action checks the caller before it starts a pipeline or returns an in-app route.
- [Collections API](api.md) - Every HTTP route of the Collections service, with its inputs, response and a request example, generated from the route handlers.
- [Collections architecture](architecture.md) - The components of the Collections service, what triggers each worker, the stores it uses, how its functions are isolated, and code-derived structural facts.
- [Collections cover art](cover-art.md) - How a collection's poster, banner and square covers are set from an asset, an upload or the automatic choice, how the caller is authorized before any byte is stored, and how replaced images are released.
- [Collections data model](data-model.md) - The rows the Collections service stores, their keys and indexes, the fields of each row, how versions guard writes, and the two search indexes projected from the table.
- [Collections events](events.md) - The events the Collections service publishes through its relay, the events it consumes, the realtime messages it pushes, and how each is delivered and kept idempotent.
- [Collections hierarchy](hierarchy.md) - How collections nest, how a collection is created under a parent, how a move is checked and written, how descendants' paths are rewritten, and how children and ancestors are read.
- [Collections lifecycle](lifecycle.md) - How a collection is soft-deleted, recovered and purged after 30 days, how deletions and membership changes elsewhere clean up items, owners and grants, and how a deleted tenant's data is erased.
- [Collections listing and favorites](listing.md) - How the collection list is answered from the collections index and filtered by access on table rows, which filters and sorts exist, how favorites work, and how the indexer keeps the index current.
- [Collections items and ordering](membership.md) - How assets, asset segments and entities become items of a collection, how inclusions and exclusions decide presence, how play order is kept, and how items are listed and looked up.
- [Collections](overview.md) - The Collections service groups assets, asset segments and entities into named, nestable, shareable sets that people fill by hand or that rules fill automatically.
- [Collections rules](rules.md) - How a collection rule is stored and registered as a saved match in Search, how hits, misses and backfills become item inclusions, and how a rule is synced, changed and deleted.
- [Collections sharing and access](sharing.md) - How the Collections service decides what a caller may do on a collection, how grants, inherited access, tenant-wide grants and ownership transfer work, and how a move changes who can read.
- [Collections types](types.md) - What a collection type holds, how the default type is created, how a type binds a Schema block that validates collection metadata, which item rules it enforces, and how types are managed.
