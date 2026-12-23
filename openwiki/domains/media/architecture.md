---
type: Domain Reference
title: Media architecture
description: The components of the Media service, how a signature is produced and how the signing key is provisioned, with code-derived structural facts.
status: draft
owners:
- media-platform
sources:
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
provenance:
  extracted:
  - '14 HTTP route(s) parsed from @app.<verb>() decorators (verb+path).'
  - '0 event class(es) defined in domain/events.py; 0 class(es) confirmed emitted via a direct publish_event(Class(...)) call.'
  - 'Emission mechanisms detected: none detected via known patterns.'
  - '1 worker directory/directories with handler.py.'
  inferred:
  - The components, triggers and stores of the Media service.
---

# Media architecture

## Components

```mermaid
flowchart LR
    client[Web application] --> gw[API Gateway]
    gw --> api[Media API function]
    api --> sign[Signing material loader]
    sign --> ssm[(SSM parameters)]
    sign --> sm[(Secrets Manager)]
    api --> dom[Access-session domain]
    api --> shared[Shared CloudFront signer]
    dom --> shared
    client -- signed request --> cf[CloudFront /media/*]
    cf --> rewrite[Origin path rewrite]
    rewrite --> derived[(Derived bucket)]
    rewrite --> display[(Display bucket)]
```

The diagram shows the API function building signatures from loaded signing material, and the
CloudFront behaviors that verify those signatures and read from the two buckets.

`MediaApiFn` is deployed by `AssetServiceStack` from `backend/src/media/api/`. Its handler registers
the health route, then the two route modules. The package layout follows the
[domain layering concept](../../concepts/domain-layering.md): `api/` holds the routes and the loader,
`domain/` holds the cookie logic, and `workers/` holds the provisioner. The domain layer
(`layers/domain-media`) ships `domain/` and depends on `cryptography`. The signer itself lives in
`shared_utilities.cloudfront_signer`, and `domain/cloudfront_signer.py` re-exports it.

## Signing material

Both signing routes call `get_signing_material()` in `api/signing.py`. It returns the CloudFront
domain, the key pair identifier and the parsed RSA private key, or `None` when the signing plane is
not configured.

- A container caches the result for 300 seconds, measured on a monotonic clock. `None` is never
  cached, so a plane that is provisioned later is picked up on the next call.
- Each of the three values comes from its environment variable when set, and otherwise from the
  SSM parameter whose path is in the matching `*_SSM_PARAM` variable. The missing values are read
  with one `GetParameters` call. A parameter that is absent or blank counts as missing.
- The private key is read in parallel with the parameters, in a second lane of a two-thread pool.
  The secret is addressed by its ARN when the environment carries it, and otherwise by its
  deterministic name (`MEDIA_SIGNING_KEY_SECRET_NAME`).
- The ARN published in SSM is the authority. When the key was read by name and the secret's ARN
  differs from the published one, or the read failed, the loader reads the secret again by the
  published ARN.
- When the parameter read raises an exception, the loader treats the plane as not configured and
  returns `None`. When any of the three values stays empty, it also returns `None`.
- The PEM is parsed once per cache fill with the key validation that `cryptography` performs. A key
  that is not RSA raises `ValueError`.

The boto3 clients are created on the request thread before either lane starts, because the default
boto3 session is not thread-safe.

## Request flows

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as Media API
    participant S as SSM and Secrets Manager
    participant C as CloudFront
    B->>A: POST /media/access-session
    A->>A: Read tenant from the request context
    A->>S: Load signing material (cached 300 s)
    A->>A: Sign policy for the tenant glob
    A-->>B: 200 with three Set-Cookie headers
    B->>C: GET /media/{kind}/tenant/{tenant}/... with cookies
    C-->>B: Object bytes
```

The sequence shows a session being minted and then used for a read; CloudFront verifies the cookies
against the trusted key group without calling the API again.

### Access session

`POST /media/access-session` reads the tenant with `require_tenant_id`, loads the signing material
and returns `503 MEDIA_DELIVERY_NOT_CONFIGURED` when it is absent. Otherwise it signs a custom policy
whose resource is `https://{domain}/media/*/tenant/{tenantId}/*` and whose expiry is the current time
plus `MEDIA_COOKIE_TTL_SECONDS`. The response body is `{"expiresAt", "ttlSeconds"}`. The three
cookies, `CloudFront-Policy`, `CloudFront-Signature` and `CloudFront-Key-Pair-Id`, are set with
`Path=/media`, `Max-Age` equal to the TTL, `Secure`, `HttpOnly` and `SameSite=Lax`.

`DELETE /media/access-session` needs no signing material. It reads the tenant to reject
unauthenticated callers, then sets the same three cookies to an empty value with `Max-Age=0`, and
returns `{"ended": true}`. It succeeds when the browser holds no cookies.

### Signed URL

`POST /media/sign-url` takes exactly one of `url` and `key`.

1. The loader supplies the media domain. A missing plane returns `503`.
2. With a `key`, the route builds `https://{domain}/media/{kind}/{key}`, where `kind` is `proxy` or
   `thumb` and defaults to `thumb`. Leading `/` characters of the key are removed.
3. The route parses the URL and requires scheme `https`, host equal to the media domain and a path
   that starts with `/media/`.
4. The path must contain no `..` segment and must contain `/tenant/{tenantId}/` or
   `/tenants/{tenantId}/` for the caller's tenant.
5. The route signs a custom policy whose resource is the exact URL, with expiry at the current time plus
   `MEDIA_URL_TTL_SECONDS` (default 3,600), and returns
   `{"data": {"url", "expiresAt"}, "error": null}`.

The signed URL appends `Policy`, `Signature` and `Key-Pair-Id` to the query string, using
CloudFront's URL-safe base64 alphabet (`+` becomes `-`, `=` becomes `_`, `/` becomes `~`).

## Signing key provisioner

`workers/signing_key_provisioner` is not an event, queue or schedule worker. It is the handler of a
CloudFormation custom resource of type `Custom::MediaSigningKey`, declared in `MediaDelivery` and
wrapped by a `CustomResourceProvider`.

| Request type | Behavior |
|---|---|
| Create | Generates an RSA 2048-bit key pair, registers the public key and a key group containing it, writes the private key as PKCS#8 PEM to the secret named in `SecretArn`, and returns the public key identifier as the physical resource identifier together with `KeyPairId` and `KeyGroupId`. |
| Update | Returns the existing physical resource identifier and changes nothing. |
| Delete | Deletes the key group found by its name, then the public key named by the physical identifier. A failure is logged and does not fail the stack deletion. |

Each create uses a new random `CallerReference`, so CloudFront always registers a fresh public key
that matches the key just generated. When creation fails with an `AlreadyExists` error, a key group
or public key with the same name is already registered. The provisioner deletes
both by name, key group first because CloudFront refuses to delete a public key that a key group
references, and creates the pair again.

## Deployment of the delivery plane

`MediaDelivery` (`infra/constructs/edge/media_delivery.py`) is created by the user interface stack
and contributes four CloudFront behaviors, which the stack merges into the single distribution:

| Path | Origin | Response headers |
|---|---|---|
| `/media/proxy/*` | Derived bucket | CloudFront `CORS_ALLOW_ALL_ORIGINS` |
| `/media/thumb/*` | Derived bucket | CloudFront `CORS_ALLOW_ALL_ORIGINS` |
| `/media/tiles/*` | Derived bucket | CloudFront `CORS_ALLOW_ALL_ORIGINS` |
| `/media/display/*` | Display bucket | A hardened policy; see [overview](overview.md#security-and-tenancy) |

Every behavior reaches its bucket through origin access control, allows `GET` and `HEAD` only,
redirects HTTP to HTTPS, compresses responses and names the trusted key group, so a request without
a valid signature is refused by CloudFront. A CloudFront Function strips the first two path segments
(`/media/{kind}`) at the viewer request, so the object key is tenant-first: `/media/thumb/tenant/{tenantId}/{key}`
reads the object `tenant/{tenantId}/{key}`. Because the function strips the kind positionally, the tenant
cookie policy covers every kind with one wildcard.

The construct also creates the empty secret, and publishes the key pair identifier and the secret
ARN to SSM. The CloudFront domain parameter is published separately by the user interface stack.

## Stores

The service owns no table. It reads the secret and three SSM parameters; see
[overview](overview.md#data-model).

## Related

- [Overview](overview.md)
- [API](api.md)
- [Assets delivery](../assets/delivery.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
## HTTP API (14 routes, verified from decorators)

- **GET** (11): `/media/tams/<asset_id>/flows`, `/media/tams/<asset_id>/flows/<flow_id>`, `/media/tams/<asset_id>/flows/<flow_id>/segments`, `/media/tams/<asset_id>/sources/<source_id>`, `/media/tams/<asset_id>/window`, `/media/tams/preview/<integration_id>/<source_ref>/flows`, `/media/tams/preview/<integration_id>/<source_ref>/flows/<flow_id>`, `/media/tams/preview/<integration_id>/<source_ref>/flows/<flow_id>/segments`, `/media/tams/preview/<integration_id>/<source_ref>/sources/<source_id>`, `/media/tams/preview/<integration_id>/<source_ref>/window`, `/media/tams/preview/<integration_id>/sources`
- **POST** (2): `/media/access-session`, `/media/sign-url`
- **DELETE** (1): `/media/access-session`

## Events

No `domain/events.py` class definitions in this package.

No direct `publish_event(Class(...))` call was found.

## Worker directories with handler.py (1)

`signing_key_provisioner`

Trigger type (queue/stream/schedule/rule) is not inferred from the name; check the CDK event source.

## Python domain modules (6)

`access_session`, `cloudfront_signer`, `media_gate`, `tams_scope`, `tams_window`, `ts_probe`

## shared_utilities imports (AST)

`(root)`, `cloudfront_signer`, `health_route`, `http_client`, `http_exceptions`, `live_sources.metrics`, `models`, `request_context`, `service_signing`, `service_urls`, `tams`, `tams.models`
<!-- generated:facts:end -->
