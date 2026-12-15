# Files

- [Integrations API](api.md) - Every HTTP route of the Integrations service, with its inputs, response and a request example, generated from the route handlers.
- [Integrations architecture](architecture.md) - The components of the Integrations service, what triggers each function, the stores it uses, its IAM boundary, and code-derived structural facts.
- [Integration credentials](credentials.md) - How the Integrations service creates, validates, stores, masks, updates, deletes, resolves and reveals the credentials of an integration.
- [Integrations events](events.md) - The events the Integrations service publishes, which code emits each one, and how they are delivered.
- [Integrations](overview.md) - The Integrations service stores the credentials Media Lake uses to reach external systems, controls who can resolve them, and registers the external state machines a pipeline may start.
- [Integration OAuth sign-in](oauth-sign-in.md) - How a user signs in to an OAuth provider such as Box from the web app, how the state and PKCE protect the flow, and how the tokens and the signed-in account are stored.
- [Integration rotation and token refresh](rotation.md) - How credentials rotate, how the rotation schedule and reminders work, and how the token refresh worker renews OAuth access tokens.
- [External state machine targets](sfn-targets.md) - How the Integrations service registers external Step Functions state machines, discovers the state machines of the account, and maintains the IAM role that pipelines assume to start them.
