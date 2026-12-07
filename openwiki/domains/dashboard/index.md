# Files

- [Dashboard API](api.md) - Every HTTP route of the Dashboard service, with its inputs, response and a request example, generated from the route handlers.
- [Dashboard architecture](architecture.md) - The components of the Dashboard service, the store it uses, how it is deployed, and code-derived structural facts.
- [Dashboard events](events.md) - The events the Dashboard service publishes, the realtime notification it sends to a user's other devices, and how both are delivered.
- [Dashboard governance](governance.md) - How the tenant standard and the platform default dashboards are written, versioned and seeded, and how their history is kept.
- [Dashboard layouts and widget definitions](layouts.md) - The widget definition catalog, the size rules it sets, and the validation that every dashboard write passes.
- [Dashboard](overview.md) - The Dashboard service stores personal dashboards and the tenant and platform dashboards that govern them, and resolves the dashboard each user sees.
- [Personal dashboards](personal-dashboards.md) - How users create, change, copy, reset and delete personal dashboards, and how the default dashboard pointer and its shadow stay consistent.
- [Dashboard resolution](resolution.md) - How the Dashboard service chooses the dashboard a user sees, how enforcement flags restrict customization, and how a governing update is signalled.
