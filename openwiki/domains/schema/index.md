# Files

- [Schema API](api.md) - Every HTTP route of the Schema service, with its inputs, response and a request example, generated from the route handlers.
- [Schema architecture](architecture.md) - The components of the Schema service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Schema blocks](blocks.md) - How blocks are created, edited, copied and governed: namespace, plane and scope, presentation, display-name history, status and instance-metadata configuration.
- [Schema platform catalog and crop lanes](catalog.md) - How the seeded platform catalog is declared, written and changed, how tenants read it, and how reframe crop lanes are created.
- [Schema compilation, mappings and capabilities](compilation.md) - How the service compiles block majors and profile sets into artifacts, derives content-index mappings, and builds the capabilities document.
- [Schema data model](data-model.md) - The records of the Schema service, how the schema table keys them, and how the platform catalog and the outbox are stored.
- [Schema design rules and retired concepts](design-rules.md) - The schema rules that no other page states, the concepts that earlier schema documents described and the code no longer has, and the decision to leave probed facts unversioned.
- [Schema events](events.md) - The events the Schema service publishes and consumes, how it delivers them, and which services react to them.
- [Schema fields](fields.md) - The field registry: the value types, how a field is created and edited, its capability floor, and how a field becomes a search mapping.
- [Schema block majors and publishing](lifecycle.md) - How a block major is drafted, published, deprecated and archived, and the checks and events that each step runs.
- [Schema](overview.md) - The Schema service defines the shape of metadata: fields, blocks and their versions, profiles and mounts, and the contracts that other services validate, index and search against.
- [Schema profiles, mounts and composition](profiles.md) - How axes, profiles and mounts are authored, which conflicts the service refuses, and how a set of profiles compiles to one artifact.
