# Files

- [Platform Ops API](api.md) - Every HTTP route of the Platform Ops service, with its inputs, response and a request example, generated from the route handlers.
- [Platform Ops architecture](architecture.md) - The components of the Platform Ops service, what triggers each function, the stores it uses, and code-derived structural facts.
- [Platform Ops cost reads and reconciliation](cost.md) - How the service reads deduplicated cost across publishing domains, and how the scheduled reconciler compares computed spend with the AWS bill and publishes the drift.
- [Platform Ops DLQ escalation](dlq-escalation.md) - How the DLQ escalator records every dead-lettered message in the failed-message store, which fields it recovers, and how the store keys and converges items.
- [Platform Ops DLQ inbox](dlq-inbox.md) - How operators list, group, replay and discard failed messages, the states a failed message moves through, and the rules that refuse an action.
- [Platform Ops events](events.md) - The events the Platform Ops service publishes and the services that react to them.
- [Platform Ops health observability](health.md) - How the service composes per-domain health bands, timelines, markers, queue inventory and self-tests from CloudWatch on request, and how it caches the result.
- [Platform Ops](overview.md) - The Platform Ops service shows operators the health of every service, keeps every dead-lettered message in an inbox they can replay or discard, reports cost and its drift from the AWS bill, and offers guarded consoles for OpenSearch, Neptune and S3 Vectors.
- [Platform Ops service consoles](service-console.md) - How the OpenSearch, Neptune and S3 Vectors consoles run presets and queries, which commands the guard refuses, and how each command is audited.
