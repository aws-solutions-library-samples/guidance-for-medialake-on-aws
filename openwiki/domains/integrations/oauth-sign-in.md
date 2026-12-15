---
type: Domain Topic
title: Integration OAuth sign-in
description: How a user signs in to an OAuth 2.0 authorization-code provider such as Box from the web app, how state and PKCE protect the flow, and what is stored.
status: draft
owners:
- media-platform
sources:
- id: signin-service
  title: backend/src/integrations/domain/oauth_signin.py
  resource: ../../../backend/src/integrations/domain/oauth_signin.py
- id: providers
  title: backend/src/integrations/domain/oauth_providers.py
  resource: ../../../backend/src/integrations/domain/oauth_providers.py
- id: state-store
  title: backend/src/integrations/infra/oauth_state_store.py
  resource: ../../../backend/src/integrations/infra/oauth_state_store.py
- id: oauth-client
  title: backend/src/integrations/infra/oauth_client.py
  resource: ../../../backend/src/integrations/infra/oauth_client.py
- id: refresh-lock
  title: backend/src/integrations/infra/refresh_lock.py
  resource: ../../../backend/src/integrations/infra/refresh_lock.py
- id: web-app-origins
  title: backend/src/integrations/infra/web_app_origins.py
  resource: ../../../backend/src/integrations/infra/web_app_origins.py
- id: signin-routes
  title: backend/src/integrations/api/routes/oauth_sign_in.py
  resource: ../../../backend/src/integrations/api/routes/oauth_sign_in.py
- id: box-probe
  title: backend/src/integrations/infra/probes/box.py
  resource: ../../../backend/src/integrations/infra/probes/box.py
- id: callback-page
  title: frontend/src/features/integrations/components/OAuthSignInCallbackPage.tsx
  resource: ../../../frontend/src/features/integrations/components/OAuthSignInCallbackPage.tsx
---

# Integration OAuth sign-in

## Overview

An integration with the method `oauth2_authorization_code` gets its tokens by a user signing in to
the provider. The flow is generic. A provider listed in `domain/oauth_providers.py` (today `box`)
only needs a client id and secret from the person; any other provider uses the addresses the person
types. The provider returns the browser to a Media Lake web app page behind login, and the page posts
the one-time code to the API. No backend address is open to the internet for the flow.

## Rules and behaviour

### Start

`POST /integrations/{id}/oauth/authorize` with `{ "redirectUri": "<web app origin>/integrations/oauth/callback" }`
returns `authorizeUrl` and `expiresAt`. The caller needs `integrations:update` and must be a user
(a service caller is refused with `403`). The integration must use the method, be `active`, and hold
a client id and authorization address. The redirect URI must be https with the exact path
`/integrations/oauth/callback` and no credentials, query or fragment, and its origin must be this
deployment's web app. The API function reads the CloudFront domain from the SSM parameter named in
`WEB_APP_ORIGIN_SSM_PARAM` (once per warm container); when it cannot be read, every redirect is
refused. `http://localhost` is accepted only when `OAUTH_ALLOW_LOCALHOST_REDIRECT` is `true`, which
the stack sets outside `prod`.

The URL carries `response_type=code`, `client_id`, `redirect_uri`, a random `state`, the PKCE
`code_challenge` with `code_challenge_method=S256`, and `scope` from the stored credential. The
customer must register the same redirect URI on their own provider app; the integration form shows it.

### Pending state

A row in the integrations table, keyed by the tenant and a SHA-256 of the `state`, holds the user id,
integration id, PKCE verifier and redirect URI. It lives 10 minutes (the table's TTL removes it
later; the expiry is also checked when it is used). The raw `state` is not stored.

### Complete

`POST /integrations/oauth/complete` with `{ "code", "state" }`. The pending row is deleted in a
conditional write that requires the same tenant, the same user and an unexpired row, so a state works
once, and another user's attempt neither succeeds nor burns it. An unknown, used, expired or foreign
state all answer `400 OAUTH_STATE_INVALID`. Then the service:

1. Exchanges the code at the stored `tokenUrl` with the client secret and the PKCE verifier. The
   address is checked against the SSRF rules first and redirects are refused. A refused code answers
   `400 OAUTH_CODE_REFUSED`; an unreachable provider `502 OAUTH_PROVIDER_UNAVAILABLE`.
2. For a listed provider, reads the signed-in account (Box: the `users/me` call, `id` and `login`).
3. Refuses a different account than the one first connected: `409 OAUTH_ACCOUNT_MISMATCH`, nothing
   stored.
4. Takes the integration's token lock, the same DynamoDB lock the refresh worker holds
   (`refresh_lock_until` on the record, 30 seconds), waiting up to 10 seconds. If a refresh is still
   running it answers `409 OAUTH_REFRESH_IN_PROGRESS` and stores nothing (the code is spent; sign in
   again). Under the lock it reads the record and secret again, so it builds on what a refresh stored.
5. Writes `accessToken`, `refreshToken` and `tokenExpiresAt` (the real expiry from `expires_in`) to
   the secret, and sets `oauth_state` on the record: `authorizationStatus` `authorized`,
   `tokenExpiresAt`, `tokenRefreshedAt`, `connectedAt`, `connectedBy` and `account` (`id`, `login`).
   With a refresh token it also enters the integration in the refresh schedule. If the record write
   hits a version conflict (someone edited the record), the record is read again and written once
   more; if another rotation replaced the secret meanwhile, the conflict stands (`409
   CONFLICT`) instead of recording stale tokens.
6. Releases the lock, publishes `CredentialRotated` with `reason` `oauth_sign_in`, writes a
   `credential_rotated` audit row (reason `oauth_sign_in`) and clears the resolution cache.

The Gateway does not log request or response bodies of `/integrations/*`, so the code is not logged
there.

### Box

| Item | Value |
|---|---|
| Provider, type, method | `box`, `storage_connector`, `oauth2_authorization_code` |
| Authorize / token address | `https://account.box.com/api/oauth2/authorize` / `https://api.box.com/oauth2/token` |
| Scopes | `root_readwrite manage_webhook` |
| Optional secrets | `webhookSigningKeyPrimary`, `webhookSigningKeySecondary`. The webhooks ingress reads these two fields from this secret (connector endpoint profile `box`, described in the webhooks service design record); an empty field leaves that signature unverifiable, and with both empty every Box delivery is refused |

Box lets a token download file content only with `root_readwrite` (Box's scopes guide: "Necessary to download files and folders"). A `root_readonly` token lists files and answers `403 access_denied_insufficient_permissions` to a download, so the Box app must have **Write all files and folders stored in Box** ticked. The connector never writes to Box. A sign-in always asks for the provider's current scopes and stores them when it completes, so an integration made with older scopes gets the current ones by reconnecting.

### Lost authorization

See [rotation](rotation.md#token-refresh). A user who signs in again (same account) restores it. The
connectors that use the integration show "reconnect" until then; see
[connector health](../connectors/health.md#integration-authorization).

## Errors

| Code | Status | Meaning |
|---|---|---|
| `OAUTH_NOT_SUPPORTED` | 400 | The integration does not use the method. |
| `OAUTH_STATE_INVALID` | 400 | Unknown, used, expired or another user's state. |
| `OAUTH_CODE_REFUSED` | 400 | The provider refused the code. |
| `OAUTH_ACCOUNT_MISMATCH` | 409 | Another account than the first one. |
| `OAUTH_REFRESH_IN_PROGRESS` | 409 | A token refresh held the integration's lock for the whole wait. |
| `OAUTH_PROVIDER_UNAVAILABLE` | 502 | The provider could not be reached or answered unusably. |
| `CONFLICT` | 409 | The integration's credentials were replaced during sign-in; start again. |

## Related

- [Credentials](credentials.md)
- [Rotation and token refresh](rotation.md)
- [Events](events.md)
