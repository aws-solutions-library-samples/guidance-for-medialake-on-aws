# Files

- [Notifications API](api.md) - Every HTTP route of the Notifications service, with its inputs, response and a request example, generated from the route handlers.
- [Notifications architecture](architecture.md) - The components of the Notifications service, how each function is triggered, the stores it uses, and code-derived structural facts.
- [Notifications bridges](bridges.md) - How the bridge functions consume events from other services, decide who to notify, and hand each notification to the delivery path.
- [Notifications delivery](delivery.md) - How one notification is filtered by preferences, stored exactly once, routed to channels and pushed in realtime, and how an administrator sends one to another member.
- [Notifications events](events.md) - The events the Notifications service consumes and publishes, and how the service receives them.
- [Notifications inbox](inbox.md) - How a user lists, counts, reads and dismisses notifications, and how preferences and topic subscriptions behave.
- [Notifications](overview.md) - The Notifications service turns events from other services into a per-user inbox and a realtime push, and exposes the inbox, preferences and topic subscriptions through an HTTP API.
