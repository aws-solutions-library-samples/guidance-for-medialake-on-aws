# Files

- [Users administration](administration.md) - How a tenant administrator and a platform operator create, list, change, disable, reset and delete users, and the errors each operation returns.
- [Users API](api.md) - Every HTTP route of the Users service, with its inputs, response and a request example, generated from the route handlers.
- [Users architecture](architecture.md) - The components of the Users service, what triggers each of them, the stores it uses, and code-derived structural facts.
- [Users tenant deprovisioning](deprovisioning.md) - How the Users deprovision worker erases the users data of a deleted tenant, deletes orphaned identities and acknowledges the erasure.
- [Users events](events.md) - The events the Users service publishes and consumes, how it delivers them, and which services react to them.
- [Users list read model](list-read-model.md) - How the tenant user list reads identity attributes mirrored onto membership rows, and how the service keeps the mirror consistent with Cognito.
- [Users](overview.md) - The Users service administers the people of a tenant over the identity provider and serves the signed-in person's profile, account, tenants and assistant context.
- [Users self-service identity](self-service.md) - The profile, account, tenant and assistant-context routes the Users service serves under /me for the signed-in person, and how it resolves tenant names and team names.
