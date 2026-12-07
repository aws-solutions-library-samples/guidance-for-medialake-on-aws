# Files

- [Reviews access rules](access.md) - Which permissions and object-level rules decide who may see and act on a review, and how the viewer capabilities report them.
- [Reviews annotations and comments](annotations.md) - How reviewers attach annotations to a review, how threaded comments and mentions work, and which writes the review's status and cycle allow.
- [Reviews API](api.md) - Every HTTP route of the Reviews service, with its inputs, response and a request example, generated from the route handlers.
- [Reviews architecture](architecture.md) - The components of the Reviews service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Reviews data model](data-model.md) - The keys, items and indexes of the reviews table, and the search projection built from it.
- [Reviews decisions](decisions.md) - How a decision is submitted, validated, replayed and finalized, how segment decisions aggregate, and how checklists, change requests and pipeline callbacks work.
- [Reviews events](events.md) - The events the Reviews service publishes and consumes, and who reacts to them.
- [Identity reviews](identity.md) - How identity naming and merge reviews carry typed payloads, which outcomes a reviewer may choose, which writes the service makes in the Entities service, and how erasure redacts review evidence.
- [Reviews lifecycle](lifecycle.md) - How a review is created, the statuses it moves through, how deadlines and timeouts apply, and how it is updated, resubmitted, cancelled or closed by a deleted asset.
- [Reviews](overview.md) - The Reviews service routes human review work through queues, claims, decisions, annotations and deadlines, and reports each outcome to the pipeline or agent that asked for it.
- [Reviews queues, filters and types](queues.md) - How queues, members, claims, Next, reassignment, saved filters, review types and the people directory work.
