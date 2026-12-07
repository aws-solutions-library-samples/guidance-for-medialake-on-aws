# Files

- [Collections API](api.md) - Every HTTP route of the Collections service, with its inputs, response and a request example, generated from the route handlers.
- [Collections architecture](architecture.md) - The components of the Collections service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Collections cover art](cover-art.md) - How a collection gets curated cover images in the poster, banner and square slots, how attribution is checked, how replaced images are released, and how the credits list works.
- [Collections data model](data-model.md) - The records the Collections service stores, their keys and fields, the single index that serves two lookups, and the search document projected from each collection.
- [Collections events](events.md) - The events the Collections service publishes and consumes, the realtime messages it pushes, and how each is delivered.
- [Collections hierarchy, deletion and recovery](lifecycle.md) - How collections nest, move, are soft-deleted, recovered and purged, and how the purge sweep removes expired collections and releases their cover art.
- [Collections listing and search](listing.md) - How the collection list is answered from the OpenSearch projection, how the indexer keeps it current, which filters and sorts exist, and how the list falls back to a table scan.
- [Collections items and ordering](membership.md) - How assets and asset segments become items of a collection, how their play order is kept, how removal by hand differs from removal by a rule, and how a purged asset leaves every collection.
- [Collections](overview.md) - The Collections service groups assets and asset segments into named, nestable, shareable sets, either by hand or by rules.
- [Collections dynamic rules](rules.md) - How rules select assets for a dynamic or hybrid collection, how a preview and an evaluation run, and how the rule evaluator reconciles membership.
- [Collections sharing and access](sharing.md) - How a collection is owned, shared with users and teams, and checked per caller, including team roles, permission levels, expiry, ownership transfer, the people picker and favorites.
- [Collections types](types.md) - What a collection type is, how the default type is created, how custom types are managed, and which type fields the service stores without applying them.
