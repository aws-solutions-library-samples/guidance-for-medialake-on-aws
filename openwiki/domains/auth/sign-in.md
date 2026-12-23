---
type: Domain Topic
title: Auth sign-in and password reset
description: How the Cognito user pool, its triggers and its clients sign people in and put tenant, team and permission claims into tokens, and how signed-out users reset a password.
status: draft
owners:
- media-platform
sources:
- id: auth-stack
  title: infra/stacks/auth_stack.py
  resource: ../../../infra/stacks/auth_stack.py
- id: auth-api-service-stack
  title: infra/stacks/auth_api_service_stack.py
  resource: ../../../infra/stacks/auth_api_service_stack.py
- id: pre-token-gen
  title: backend/src/auth/pre_token_gen/handler.py
  resource: ../../../backend/src/auth/pre_token_gen/handler.py
- id: custom-message
  title: backend/src/auth/custom_message/handler.py
  resource: ../../../backend/src/auth/custom_message/handler.py
- id: post-authentication
  title: backend/src/auth/post_authentication/handler.py
  resource: ../../../backend/src/auth/post_authentication/handler.py
- id: password-reset
  title: backend/src/auth/password_reset/handler.py
  resource: ../../../backend/src/auth/password_reset/handler.py
- id: deploy-config-models
  title: infra/config/models/yaml_models.py
  resource: ../../../infra/config/models/yaml_models.py
- id: edge-stack
  title: infra/stacks/edge_stack.py
  resource: ../../../infra/stacks/edge_stack.py
- id: api-gateway-constants
  title: infra/constants/_infrastructure.py
  resource: ../../../infra/constants/_infrastructure.py
- id: rest-api-construct
  title: infra/constructs/edge/rest_api.py
  resource: ../../../infra/constructs/edge/rest_api.py
---

# Auth sign-in and password reset

## Overview

People sign in to Cognito, and Cognito calls three Lambda triggers of this service: one adds the
tenant, team and permission claims to each token, one writes the email templates, and one creates
memberships for users who arrive through an enterprise identity provider. The authorizer reads the
claims and trusts them after it verifies the token signature. A separate public function lets a
signed-out user reset a password without calling Cognito from the browser.

## Rules and behaviour

### User pool

- Self sign-up is off. Users arrive through an invitation (`AdminCreateUser`), the deploy-time
  initial user, or an enterprise identity provider.
- Users sign in with their email address. The username alias is off, so Cognito's internal
  username is an opaque identifier. The pool matches email addresses without regard to letter case
  (`sign_in_case_sensitive=False`) for sign-in and password reset. Cognito cannot change this on an
  existing pool, so changing it replaces the pool and every user.
- Email is required, mutable and auto-verified. Account recovery is by email only.
- The password policy requires at least 8 characters with a lower-case letter, an upper-case letter,
  a digit and a symbol. A temporary password is valid for 7 days.
- Multi-factor authentication follows `cognito.mfa`. The only second factor is TOTP, and SMS is off.
- The pool uses the Cognito Plus plan with full-function threat protection.
- The pool's removal policy is destroy, so deleting the stack deletes the pool.
- The custom attributes are `tenant_id`, `role`, `permissions` and `teams` (256, 256, 2,048 and
  2,048 characters at most), `idp_source` (256) and `idp_groups` (2,048). Cognito cannot remove or
  resize a custom attribute after it exists.
- The hosted UI domain prefix is `{prefix}-{env}-{first 7 characters of the account}`. The stack
  refuses to synthesize when the account is not known, because the prefix is unique across
  accounts.
- The domain serves Cognito managed login (version 2), not the classic hosted UI. Every app
  client that sends a person to the hosted pages carries Media Lake's style
  (`AWS::Cognito::ManagedLoginBranding`, from `infra/constructs/core/managed_login_branding.py`):
  the web client and the external MCP client in the auth stack, and each MCP client family in the
  MCP access stack. The style is the logo, a background and Media Lake's colours for light and
  dark, and the page follows the device's colour scheme. A client with no style answers "Login
  pages unavailable" (HTTP 403), so the domain is created after the auth stack's two styles, and
  the machine clients (`client_credentials`) have none.
- The identity pool allows no unauthenticated identities. Its authenticated role carries no policy
  statements in this stack.
- When `cognito.waf.enabled` is `true`, a regional WebACL is attached to the pool with the AWS IP
  reputation rule and a per-source-IP rate rule (`cognito.waf.rate_limit_per_5min`, default 2,000
  per five minutes). The rate rule answers HTTP 429 with a Cognito-shaped
  `TooManyRequestsException` body. The ACL has no password-reset rule, because the password
  functions of the platform reach Cognito from shared addresses. The CloudFront ACL limits those
  routes by client address instead.

### App clients

| Client | Type | Flows | Tokens |
|---|---|---|---|
| Web client | Public, no secret | Authorization code grant with the `email`, `openid` and `profile` scopes. SRP and user-password sign-in. | Access and ID tokens 1 hour, refresh token 30 days. |
| External MCP client | Public, no secret | Authorization code grant with the same scopes. Callback URLs are a fixed list. | Access and ID tokens 1 hour, refresh token 7 days. |
| Agent machine clients `runtime`, `gateway`, `external-gateway` | Confidential | Client credentials, one scope each on the resource server `{prefix}-{env}-agents`. | Access token 1 hour. |

- The web client's callback URLs are `http://localhost:5173/auth/callback` and
  `http://localhost:3000/auth/callback` unless `include_localhost_urls` is off (when unset, it is
  on for every environment whose name is not `prod`), plus `https://{custom domain}/auth/callback`
  when a custom domain is set. At least one URL is required.
- The web client supports Cognito sign-in and one provider for each configured identity provider.
  `prevent_user_existence_errors` is on for every client.
- The web client reads `email`, `email_verified`, `fullname`, `given_name`, `family_name` and every
  custom attribute. It writes only the profile attributes, `idp_source` and `idp_groups`. The
  protected attributes `tenant_id`, `role`, `permissions` and `teams` are read-only, so a signed-in
  user cannot set them with `UpdateUserAttributes`.
- A custom resource copies each machine client's secret into a Secrets Manager secret named
  `{prefix}-{env}-agents-{key}-client`. Client ids and secret ARNs are published to SSM.

### Pre-token generation

Cognito invokes the pre-token-generation trigger (version 2) on every sign-in and token refresh and
waits for it. The function is read-only. It runs with 1,769 MB (one full vCPU) and a 35-second
timeout.

1. **Active tenant.** A consistent `GetItem` reads `USER#{sub}` / `ACTIVE_TENANT` in the Users
   table. Without a pointer, a query reads the user's `MEMBERSHIP#TENANT#` rows and binds the sole
   active membership. A user with no active membership, or with two or more and no pointer, gets
   no tenant claim, which sends the user to the lobby or the tenant picker.
2. **Grants.** One consistent `BatchGetItem` reads, for the chosen tenant: the tenant's `CONFIG`
   row in the config table, the user's membership row (status and role), the user's direct
   `RESOLVED_PERMISSIONS` row, the `RESOLVED_PERMISSIONS` rows of the roles `viewer`, `editor` and
   `admin`, and the user's `TEAMS` row in the Teams table. A request of more than 100 keys is
   chunked, and unprocessed keys are retried with backoff.
3. **Teams.** When the user has an active membership and teams, and the tenant is not suspended or inactive and has a `CONFIG` row, a second `BatchGetItem`
   reads each team's `RESOLVED_PERMISSIONS` row.

The function adds these claims.

| Claim | Token | Value |
|---|---|---|
| `email` | Access | The user's email, when present. |
| `custom:tenant_id` | Access and ID | The active tenant. |
| `custom:teams` | Access | The user's active team ids in that tenant, sorted, comma-separated. |
| `custom:permissions` | Access | The union of the user's direct permissions, the role's permissions and the teams' permissions, normalized and comma-separated. |

- A pointer to a tenant in which the user has no active membership is ignored, and the function resolves
  the sole membership instead.
- Only an active membership grants a role. Role `none`, or an unknown role, adds nothing.
- A tenant whose `CONFIG` status is `suspended` or `inactive`, or that has no `CONFIG` row,
  yields only the tenant claim and no teams or permissions.
- Normalization drops every scope that a wildcard in the set already grants. A full tenant grant
  collapses to `*:*`. Platform scopes stay separate.
- A set that exceeds 2,048 bytes is cut at a whole scope, so the claim never grants more than the set.
  The same limit and rule apply to the team list.
- When the function resolves no tenant, it suppresses `custom:tenant_id` in the ID token so that a
  stored attribute cannot tell the browser a tenant that the access token does not grant.
- The function overrides no groups or roles. A read fault propagates, and Cognito fails the sign-in
  rather than issue a token with unknown grants.

### Custom messages

The custom-message trigger writes the subject and HTML body of Cognito's emails. Static templates
cover sign-up, resent codes, attribute updates, attribute verification and sign-in codes.

- For `AdminCreateUser`, the email shows the user's email address as the username and the temporary
  password. Cognito requires the `{username}` placeholder in the message, so the template carries it
  in a hidden element.
- For `ForgotPassword`, the email carries the code and a link to `{domain}/login?mode=reset&email=…`.
- Both read the CloudFront domain from the SSM parameter named by `CLOUDFRONT_DOMAIN_SSM_PARAM`.
  When the parameter is unset, empty, starts with `PENDING` or cannot be read, the email omits the
  link and still sends.

### Enterprise federation

The stack registers each entry of `cognito.federation.idps` as a SAML or OIDC provider and, when
at least one exists, attaches the provisioning function to the `PostConfirmation` and
`PostAuthentication` triggers.

- A SAML provider needs an HTTPS `metadata_url`. An OIDC provider needs `issuer`, `client_id` and
  `client_secret_ssm`, which is an SSM parameter path starting with `/` or a Secrets Manager ARN,
  never the secret itself. Provider ids are unique, 3 to 50 characters, letters, digits and
  hyphens.
- An attribute mapping may target `email`, `given_name`, `family_name`, `fullname` (or `name`),
  `custom:idp_source` and `custom:idp_groups`. Any other target stops the synth.
- The provisioning function acts only on a user whose `identities` attribute names a configured
  provider with `jit_provisioning` on. It creates the user's membership in the provider's
  `tenant_id` with the role `viewer`, `invited_by` `federation:{provider}` and a users-list row
  built from the trigger's attributes. A membership that exists, in any status, is left alone, so
  signing in does not reactivate a suspended member. It stamps `custom:idp_source` with the
  provider name. Nothing an identity provider asserts changes the user's permissions.
- A user of an unconfigured provider, or a user with no `identities`, is a no-op. A configured
  provider with no tenant, a missing `sub`, or any DynamoDB or Cognito fault raises, and the
  trigger fails.
- The function does not apply `group_mapping` or `default_teams`.

### Public password reset

Two routes, `POST` `/password-reset/request` and `POST` `/password-reset/confirm`, run in
`PasswordResetFn`. The routes have no authorizer, because the caller cannot sign in. The function
calls Cognito `ForgotPassword` and `ConfirmForgotPassword` with the web client, which are
unauthenticated Cognito operations.

- **Same answer for every email.** `request` answers 202 whether or not the account exists, is
  enabled, is verified, or has reached its attempt limit. Only a pool-wide `TooManyRequestsException`
  answers 429. `confirm` answers an unknown, disabled or locked account as an invalid code.
- **Timing.** Every reply, including a 403, takes at least 1 second, so an existing account and a
  missing one look alike.
- **Origin check.** The function accepts a request only when it carries the `X-Origin-Verify` header
  that CloudFront adds, which it compares with a Secrets Manager secret. Without the header, or
  when the secret cannot be read, the answer is 403 `FORBIDDEN`. The CloudFront ACL's per-address
  limit therefore cannot be bypassed through the API Gateway address.
- **Password policy.** `confirm` checks the new password against the pool's policy, read once per
  container with `DescribeUserPool`, before calling Cognito. The check covers the minimum length
  (default 8), lower case, upper case, digits and symbols. A symbol is a punctuation character or an
  interior space. When the policy cannot be read, Cognito checks it.
- **Logs.** The function never logs the email, the code or the password, and redacts log output.
  Request validation errors name the field and not the value.
- **API Gateway.** Both routes use authorization type `NONE`, allow CORS from any origin for `POST`
  and `OPTIONS`, log without request and response bodies, and have their own stage throttle. The
  CloudFront ACL rule `PasswordResetRateLimit` limits each source address on the route prefix
  (`cloudfront.waf.password_reset_rate_limit_per_5min`, default 20 per five minutes) and answers 429.

## Interfaces

| Route | Body | Success |
|---|---|---|
| `POST` `/password-reset/request` | `email` (3 to 254 characters, an address). | 202, `{"message": "If an account exists for that email, a password reset code has been sent to it."}` |
| `POST` `/password-reset/confirm` | `email`, `code` (4 to 10 digits), `newPassword` (1 to 256 characters). | 200, `{"message": "Password reset."}` |

Both bodies reject unknown fields. The routes are outside the generated route reference because
they are not under `backend/src/auth/api/`. The function publishes the counts
`PasswordResetRequested`, `PasswordResetNotSent`, `PasswordResetThrottled`,
`PasswordResetInvalidCode`, `PasswordResetCompleted` and `PasswordResetOriginRejected`.

## Errors

| Code | Status | Condition |
|---|---|---|
| `FORBIDDEN` | 403 | The `X-Origin-Verify` header is missing or wrong, or the secret cannot be read. |
| `INVALID_CODE` | 400 | Cognito reports a mismatched or expired code, or an unknown, unauthorized, disabled or locked account, an invalid parameter, a limit or too many failed attempts. The error names `code`. |
| `PASSWORD_POLICY_VIOLATION` | 400 | The new password fails the pool policy check, or Cognito reports `InvalidPasswordException`, for example for a reused password. The error names `newPassword`. |
| `TOO_MANY_ATTEMPTS` | 429 | Cognito reports `TooManyRequestsException` on either route. |
| Request body error | 400 | An invalid email, a code that is not 4 to 10 digits, a missing field or an unknown field. |

Any other Cognito error on `confirm` is raised and ends as a server error.

## Limits

| Limit | Value |
|---|---|
| Access and ID token lifetime, web and external MCP clients | 1 hour |
| Refresh token lifetime, web client | 30 days |
| Refresh token lifetime, external MCP client | 7 days |
| Temporary password validity | 7 days |
| Minimum password length | 8 characters |
| `custom:permissions` and `custom:teams` | 2,048 bytes each |
| Pre-token function | 1,769 MB, 35 seconds |
| User-pool WAF | 2,000 requests per source address per 5 minutes, by default |
| Password-reset stage throttle | `request`: 5 per second, burst 10. `confirm`: 10 per second, burst 20 |
| Password-reset CloudFront limit | 20 per source address per 5 minutes, by default |
| Minimum password-reset reply time | 1 second |
| BatchGetItem keys per call | 100 |

## Related

- [Authorizer](authorizer.md)
- [Authentication strategies](strategies.md)
- [Users](../users/overview.md)
- [Teams](../teams/overview.md)
- [Tenants](../tenants/overview.md)
- [Me](../me/overview.md)
- [Permissions](../permissions/overview.md)
- [Overview](overview.md)
