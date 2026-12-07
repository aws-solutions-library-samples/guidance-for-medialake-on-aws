# Files

- [Permissions API](api.md) - Every HTTP route of the Permissions service, with its inputs, response and a request example, generated from the route handlers.
- [Permissions architecture](architecture.md) - The components of the Permissions service, what triggers each worker, the stores it uses, and code-derived structural facts.
- [Permissions events](events.md) - The events the Permissions service publishes and consumes, how they are delivered, and which worker handles each.
- [Pipeline and metadata grants](grants.md) - The per-action pipeline grants and metadata grants that a permission set carries, how the service validates them, and how it verifies that a metadata namespace exists.
- [Permissions](overview.md) - The Permissions service stores each tenant's permission sets, assigns them to users, teams and roles, and resolves the permissions each principal holds.
- [Permission sets](permission-sets.md) - How the Permissions service creates, validates, updates, archives and restores permission sets, assigns them to users and teams, and protects the system sets.
- [Provisioning and seeding](provisioning.md) - How the Permissions service seeds the system permission sets at deploy time, re-applies them to existing tenants, and provisions a new tenant and its first administrator.
- [Assignment and resolution](resolution.md) - How permission sets are assigned to principals, how the resolve worker computes each principal's permissions, and how the token path reads the result.
