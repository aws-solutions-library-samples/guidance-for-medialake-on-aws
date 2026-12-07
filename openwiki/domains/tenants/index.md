# Files

- [Tenants API](api.md) - Every HTTP route of the Tenants service, with its inputs, response and a request example, generated from the route handlers.
- [Tenants architecture](architecture.md) - The components of the Tenants service, the stores and permissions it uses, and code-derived structural facts.
- [Capability delegation](delegation.md) - How the platform controls which tenant settings a tenant administrator may change, and how the gate enforces that control.
- [Tenants events](events.md) - The events the Tenants service publishes, their fields, how they are delivered, and which services react to them.
- [Tenant lifecycle](lifecycle.md) - How a tenant is created, configured, deactivated, suspended, reactivated and deleted, and how other services read its status and display identity.
- [Tenant membership and invitations](membership.md) - How users join, change role in, are suspended from and leave a tenant, how invitations work, and the rule that keeps an active administrator in every tenant.
- [Tenants](overview.md) - The Tenants service owns the tenant record, its lifecycle, its members and invitations, and the platform's delegation of tenant settings.
