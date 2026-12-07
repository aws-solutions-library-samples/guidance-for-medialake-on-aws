# Files

- [Search API](api.md) - Every HTTP route of the Search service, with its inputs, response and a request example, generated from the route handlers.
- [Search architecture](architecture.md) - The components of the Search service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Search events](events.md) - The events the Search service publishes and consumes, how they are delivered and which handler reacts to each.
- [Search graph search](graph-search.md) - How POST /search/graph answers multi-hop questions over entities, relationships, assets and moments from a declarative plan.
- [Search](overview.md) - The Search service answers profile-driven content searches over assets, moments and entities, and owns the read models, caches and per-tenant providers that support them.
- [Search profiles](profiles.md) - How Search holds search profiles as a read model built from Config events, resolves and validates them at query time, and seeds the system default profile.
- [Search channels and field bindings](projections.md) - The three document kinds Search reads from a tenant's content indexes, how each channel identifier maps to a read alias, and how field bindings are derived from content index reconcile runs.
- [Search providers](providers.md) - The per-tenant Bedrock managed knowledge base that Search offers as an extra retrieval lane, its lifecycle, provisioning worker, source mirror and retrieval.
- [Search requests](query.md) - The request members, regimes, filters, sorting, paging, response shape, plan, capabilities, suggestions and telemetry of the Search API.
- [Search ranking](ranking.md) - How Search fuses channel rankings, weights channels with the intent router, caps rows per asset, reranks, orders by a field and caches the resulting ordering.
- [Search retrieval](retrieval.md) - How a search profile's channels retrieve candidates: the keyword grammar, lexical queries, vector lanes, moment merging, channel outcomes and the filters every lane carries.
