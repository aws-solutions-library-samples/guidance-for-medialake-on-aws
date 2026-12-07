# Files

- [Auth API keys](api-keys.md) - How the Auth service issues, lists, rotates and revokes tenant API keys, and how the authorizer validates one.
- [Auth API](api.md) - Every HTTP route of the Auth API-key function, with its inputs, response and a request example, generated from the route handlers.
- [Auth architecture](architecture.md) - The components of the Auth service, what triggers each function, the stores it uses, and code-derived structural facts.
- [Auth authorizer](authorizer.md) - How the custom authorizer turns an authenticated principal into an allow or deny decision, an authorizer context and an audit record.
- [Auth events](events.md) - The events the Auth service publishes, how they are delivered, and the events it consumes.
- [Auth](overview.md) - The Auth service signs users in, authenticates and authorizes every API request, and issues and revokes API keys.
- [Auth sign-in and password reset](sign-in.md) - How the Cognito user pool, its triggers and its clients sign people in and put tenant, team and permission claims into tokens, and how signed-out users reset a password.
- [Auth authentication strategies](strategies.md) - How the custom authorizer identifies a caller as a gateway client, a user, a service or an API key.
