---
type: Domain Overview
id: domain-media
title: Media
description: The Media service signs the CloudFront cookies and URLs that authorize a tenant's browser to read managed media, and provisions the signing key.
status: draft
owners:
- media-platform
resource_refs:
- domain-layer:domain-media
sources:
- id: backend-src-media
  title: backend/src/media
  resource: ../../../backend/src/media
- id: media-api-handler
  title: backend/src/media/api/handler.py
  resource: ../../../backend/src/media/api/handler.py
- id: media-signing
  title: backend/src/media/api/signing.py
  resource: ../../../backend/src/media/api/signing.py
- id: media-access-session-route
  title: backend/src/media/api/routes/access_session.py
  resource: ../../../backend/src/media/api/routes/access_session.py
- id: media-sign-url-route
  title: backend/src/media/api/routes/sign_url.py
  resource: ../../../backend/src/media/api/routes/sign_url.py
- id: media-access-session-domain
  title: backend/src/media/domain/access_session.py
  resource: ../../../backend/src/media/domain/access_session.py
- id: shared-cloudfront-signer
  title: layers/shared-utilities/python/shared_utilities/cloudfront_signer.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/cloudfront_signer.py
- id: media-signing-key-provisioner
  title: backend/src/media/workers/signing_key_provisioner/handler.py
  resource: ../../../backend/src/media/workers/signing_key_provisioner/handler.py
- id: assets-stack
  title: infra/stacks/asset_service_stack.py
  resource: ../../../infra/stacks/asset_service_stack.py
- id: media-delivery-construct
  title: infra/constructs/edge/media_delivery.py
  resource: ../../../infra/constructs/edge/media_delivery.py
- id: display-bucket-construct
  title: infra/constructs/data/display_bucket.py
  resource: ../../../infra/constructs/data/display_bucket.py
- id: route-permissions
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../../backend/src/auth/custom_authorizer/route_permissions.py
- id: deploy-defaults
  title: infra/config/defaults.py
  resource: ../../../infra/config/defaults.py
---

# Media

## Purpose

The Media service controls who can read managed media bytes through CloudFront. Proxies,
thumbnails, image tiles and curated display art sit in private S3 buckets behind the `/media/*`
paths of the web application's CloudFront distribution, and CloudFront serves them only to
requests that carry a valid signature. The Media service issues that signature: a set of
tenant-scoped signed cookies for the browser session, or a signed URL for a single object. It also
creates the CloudFront signing key at deploy time. It does not store, transform or index media.

## Responsibilities

The service owns:

- minting and expiring the tenant-scoped `CloudFront-*` session cookies;
- minting short-lived signed URLs for one managed object, after checking the object belongs to the
  caller's tenant;
- loading and caching the signing material (CloudFront domain, key pair identifier and private key);
- generating the CloudFront signing key pair at deploy time, registering the public key and key
  group, and storing the private key;
- the CloudFront `/media/*` behaviors, the origin path rewrite and the response headers on display art.

It does not own:

| Concern | Owner |
|---|---|
| Deciding which representation of an asset to play, and its bare `/media` URL | [Assets](../assets/overview.md), through resolution |
| The bytes in the derived bucket | The pipelines that write them; see [Pipelines](../pipelines/overview.md) |
| The display bucket's contents (entity key art, collection cover art) | [Entities](../entities/overview.md) and [Collections](../collections/overview.md) |
| Authenticating the caller and building the request context | [Auth](../auth/overview.md) and the [authentication concept](../../concepts/authentication-authorization.md) |
| The web application's CloudFront distribution | The user interface stack, which merges the behaviors this service defines |

## Key concepts

| Term | Meaning |
|---|---|
| Managed media | Objects in the derived bucket (kinds `proxy`, `thumb`, `tiles`) and the display bucket (kind `display`), served only through CloudFront. |
| Media kind | The second path segment of a `/media` URL: `proxy`, `thumb`, `tiles` or `display`. |
| Tenant path | The part of an object key that names the tenant: `tenant/{tenantId}/` in the managed layout, `tenants/{tenantId}/` for run artifacts and face crops. |
| Access session | The three signed cookies that authorize every `/media` read under `tenant/{tenantId}/` for the caller's tenant until they expire. Objects under `tenants/{tenantId}/` need a signed URL. |
| Signed URL | A URL whose query string carries a policy, a signature and the key pair identifier for one object. |
| Custom policy | The JSON document CloudFront verifies: a `Resource` and an expiry. Cookies use a tenant glob as the resource; signed URLs use the exact URL. |
| Key pair identifier | The identifier of the CloudFront public key. It is sent with every signature and tells CloudFront which key group verifies it. |
| Signing material | The CloudFront domain, the key pair identifier and the parsed RSA private key. |
| Signing plane | The deployed set of the key, key group and parameters. A deployment without it answers signing requests with `MEDIA_DELIVERY_NOT_CONFIGURED`. |

## Architecture

```mermaid
flowchart LR
    spa[Web application] -- cookies, signed URL --> api[Media API function]
    api --> ssm[(SSM parameters)]
    api --> sm[(Secrets Manager: private key)]
    spa -- /media/* with signature --> cf[CloudFront distribution]
    cf --> derived[(Derived bucket)]
    cf --> display[(Display bucket)]
    cfn[CloudFormation] --> prov[Signing key provisioner]
    prov --> cfkeys[CloudFront public key and key group]
    prov --> sm
    cfkeys -. trusted key group .-> cf
```

The diagram shows the browser obtaining signatures from the Media API function, presenting them to
CloudFront, and the provisioner that creates the key group CloudFront trusts and the private key
the API function reads.

One Lambda function, `MediaApiFn`, serves the three signing routes and the health route under
`/media`. It is deployed by
`AssetServiceStack` and reads its signing material from SSM and Secrets Manager. A second
function, the signing key provisioner, runs only as a CloudFormation custom resource in the user
interface stack. See [architecture](architecture.md) for the components and the signing flow.

## Data model

The service stores no records. It has no table, queue or search index, and it emits no events.
The data it uses belongs to other services or to the platform:

| Data | Where it lives | Owner |
|---|---|---|
| Signing private key (PEM) | Secrets Manager secret named `{prefix}/{env}/media/signing-private-key` | Written by the provisioner, read by the Media API |
| Key pair identifier | SSM parameter `/{prefix}/{env}/media/signing-key-pair-id` | Published by `MediaDelivery` |
| Secret ARN | SSM parameter `/{prefix}/{env}/media/signing-key-secret-arn` | Published by `MediaDelivery` |
| CloudFront domain | SSM parameter `/{prefix}/{env}/cloudfront-domain` | Published by the user interface stack |
| CloudFront public key and key group | CloudFront | Created and deleted by the provisioner |
| Managed media objects | Derived and display buckets | Pipelines, entities and collections |

The signing material is held in memory for 300 seconds per Lambda container; see
[architecture](architecture.md#signing-material).

## Interfaces

| Interface | Reference |
|---|---|
| HTTP API, `/media` | [API](api.md) |
| Events | None. The service neither publishes nor consumes events. |
| Error codes | `MEDIA_DELIVERY_NOT_CONFIGURED`, `FORBIDDEN` and `UNAUTHORIZED`, described below |
| Permissions | `backend/src/auth/custom_authorizer/route_permissions.py` |

The three signing routes require no permission, because they act only on the caller's own tenant:
`POST /media/access-session`, `DELETE /media/access-session` and `POST /media/sign-url` are
mapped to no permission in the route table, so any authenticated caller reaches them. The health
route `GET` `/media/health` requires `platform.observability:read`.

Error codes returned by the routes:

| Code | HTTP status | Condition |
|---|---|---|
| `UNAUTHORIZED` | 401 | The request context carries no tenant identifier. |
| `MEDIA_DELIVERY_NOT_CONFIGURED` | 503 | The CloudFront domain, key pair identifier or secret ARN cannot be resolved from the environment or SSM. |
| `FORBIDDEN` | 403 | `POST /media/sign-url` was refused: both or neither of `url` and `key`, an unknown `kind`, a URL whose scheme is not `https`, whose host is not the media domain or whose path does not start with `/media/`, or a path outside the caller's tenant. The `message` field names the reason. |

A request body that fails validation, and any other exception, is handled by the shared error
handlers; see the [API runtime concept](../../concepts/api-runtime.md). A failure to read the secret by its
published ARN, or a key that is not RSA, fails the request through the shared error handlers; it is
not reported as `MEDIA_DELIVERY_NOT_CONFIGURED`.

## Configuration

Runtime settings of `MediaApiFn`, set by `AssetServiceStack`:

| Setting | Value | Meaning |
|---|---|---|
| `MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM` | `/{prefix}/{env}/cloudfront-domain` | Path of the parameter that holds the CloudFront domain. |
| `MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM` | `/{prefix}/{env}/media/signing-key-pair-id` | Path of the parameter that holds the key pair identifier. |
| `MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM` | `/{prefix}/{env}/media/signing-key-secret-arn` | Path of the parameter that holds the secret ARN. |
| `MEDIA_SIGNING_KEY_SECRET_NAME` | `{prefix}/{env}/media/signing-private-key` | Deterministic secret name, read in parallel with the parameters. |
| `MEDIA_COOKIE_TTL_SECONDS` | `43200` | Lifetime of the session cookies. The route's default is also 43,200 seconds. |
| `MEDIA_URL_TTL_SECONDS` | Not set; the route's default is `3600` | Lifetime of a signed URL. |

Each of `MEDIA_CLOUDFRONT_DOMAIN`, `MEDIA_SIGNING_KEY_PAIR_ID` and `MEDIA_SIGNING_KEY_SECRET_ARN`
overrides the matching parameter when set; the deployment does not set them. The SSM paths are
passed instead of values so that the function does not depend on the order in which the stacks
deploy.

The `media_delivery` block of `infra/config/defaults.py` lists `signed_cookie_ttl_seconds`
(3,600), `signed_url_ttl_seconds` (300) and other keys. No code reads `signed_cookie_ttl_seconds`
or `signed_url_ttl_seconds`; the cookie and URL lifetimes are the environment settings above.

The deployment also fixes these values:

| Item | Value |
|---|---|
| Media API function profile | `API_PARALLEL`: 1,769 MB, 35 second timeout, one vCPU |
| Media API provisioned concurrency | 0 |
| Provisioner function | Python 3.13, ARM64, 256 MB, 2 minute timeout, 30 day log retention |
| CloudFront cache policy for `/media/*` | Default and maximum TTL 365 days, query strings, headers and cookies are not part of the cache key |

## Dependencies

| Calls | For |
|---|---|
| SSM Parameter Store | The three signing parameters, read with `GetParameters`; `GetParameter` for the health probe. |
| Secrets Manager | The private key, read with `GetSecretValue`. |
| CloudFront | The provisioner creates and deletes public keys and key groups. |
| Shared utilities | The request context, the response and error handlers, the health route and the CloudFront signer. |

| Called by | For |
|---|---|
| The web application | `POST /media/access-session` after sign-in and before expiry, `DELETE /media/access-session` on sign-out, `POST /media/sign-url` for cross-origin playback and, with a `key`, for objects that have no asset record, such as face crops. |
| Assets | The same signer code, in `shared_utilities.cloudfront_signer`, for player links; see [delivery](../assets/delivery.md). |

The Media API function does not call another service's API. The shared signer module is imported by
the Assets service, which signs its own player links and does not call this service.

## Security and tenancy

- Every signature is bound to a tenant path. The cookie policy resource is
  `https://{domain}/media/*/tenant/{tenantId}/*`, and `POST /media/sign-url` signs only a URL whose
  path contains `/tenant/{tenantId}/` or `/tenants/{tenantId}/` for the caller's own tenant.
- The tenant identifier comes from the request context that the authorizer builds. A context without
  a tenant raises `UNAUTHORIZED`; there is no default tenant.
- `POST /media/sign-url` validates the scheme, host and path of the parsed URL, not the whole string.
  The scheme must be `https`, the host must equal the media domain, and the path must start with
  `/media/`. A query string cannot carry a tenant path past the check. A path with a `..` segment is
  refused before either tenant convention is tried.
- A `key` request builds the host and the `/media/{kind}/` prefix on the server, so the caller cannot
  choose either. The tenant check still applies to the key.
- The cookies are `Secure`, `HttpOnly` and `SameSite=Lax`, have path `/media` and no `Domain`
  attribute, so the browser returns them only to the host that set them; they reach `/media/*` when
  that host is the distribution domain. `HttpOnly`
  means the browser's scripts cannot remove them; `DELETE /media/access-session` expires them.
- A removed user keeps access to the tenant's `/media/*` objects until the cookies expire (up to 12
  hours), unless they signed out.
- CloudFront requires RSA-SHA1 signatures for its custom policies. The service uses RSA-SHA1 only for
  that purpose.
- The private key is generated inside the provisioner function and written to Secrets Manager with
  `PutSecretValue`. It does not reach local disk or the CloudFormation template.
- The Media API function may read the three SSM parameters and `GetSecretValue` on secrets whose
  name begins `{prefix}/{env}/media/signing-private-key-`. The provisioner may manage CloudFront
  public keys and key groups (the actions are not resource-scoped) and write the one secret.
- Display art is served under a response-headers policy that sets `Content-Security-Policy:
  default-src 'none'; sandbox`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer` and `Cross-Origin-Resource-Policy: same-origin`. A user-supplied image that
  is opened directly on the application's origin is therefore inert. The proxy, thumbnail and tile
  behaviors use the CloudFront `CORS_ALLOW_ALL_ORIGINS` policy.
- The private key is held in Lambda memory only; the access-session route logs the tenant and
  expiry and never the key or the cookies.

## Limits

| Limit | Value |
|---|---|
| Session cookie lifetime | 43,200 seconds (12 hours) |
| Signed URL lifetime | 3,600 seconds (1 hour) |
| Signing material cache | 300 seconds per Lambda container |
| Media API function timeout | 35 seconds |
| Signing key size | RSA 2048 bits |
| Media kinds accepted for a `key` request | `proxy`, `thumb` |
| Provisioner function timeout | 2 minutes |

A `key` request cannot name the `tiles` or `display` kinds; their objects are reached with a `url`
request or with the session cookies.

## Operations

- `GET` `/media/health` runs one critical probe, `cloudfront-domain-parameter`, which reads the
  CloudFront domain parameter named by `MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM`. The probe fails when that
  variable is unset or the parameter cannot be read.
- A Lambda container loads and parses the key once per 300 seconds. The first signing call in a
  container is the slow one; later calls reuse the parsed key.
- A signing call logs `Minted media access session` or `Minted media signed URL` with the tenant and
  expiry.
- A failed provisioner call fails the CloudFormation custom resource and with it the stack
  deployment. Teardown failures of the key group or the public key are logged as warnings and do
  not block stack deletion.
- The provisioner does nothing on a custom resource update, so the key pair is created once and is not rotated in place.

## Related

- [API](api.md)
- [Architecture](architecture.md)
- [Assets delivery](../assets/delivery.md)
- [Tenancy](../../concepts/tenancy.md)
- [Authentication and authorization](../../concepts/authentication-authorization.md)
- [Domain layering](../../concepts/domain-layering.md)
- [API runtime](../../concepts/api-runtime.md)
