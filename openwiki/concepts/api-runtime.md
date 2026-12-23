---
type: Platform Concept
title: API Runtime Contract (Observed)
description: Python APIs use AWS Lambda Powertools APIGatewayRestResolver.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src
  title: backend/src
  resource: ../../backend/src
- id: layers-shared-utilities-python-shared-utilities-api-helpers-
  title: layers/shared-utilities/python/shared_utilities/api_helpers.py
  resource: ../../layers/shared-utilities/python/shared_utilities/api_helpers.py
- id: layers-shared-utilities-python-shared-utilities-models-py
  title: layers/shared-utilities/python/shared_utilities/models.py
  resource: ../../layers/shared-utilities/python/shared_utilities/models.py
- id: backend-src-auth-custom-authorizer-route-permissions-py
  title: backend/src/auth/custom_authorizer/route_permissions.py
  resource: ../../backend/src/auth/custom_authorizer/route_permissions.py
- id: layers-shared-utilities-python-shared-utilities-middleware-py
  title: layers/shared-utilities/python/shared_utilities/middleware.py
  resource: ../../layers/shared-utilities/python/shared_utilities/middleware.py
- id: layers-shared-utilities-python-shared-utilities-log-redaction-py
  title: layers/shared-utilities/python/shared_utilities/log_redaction.py
  resource: ../../layers/shared-utilities/python/shared_utilities/log_redaction.py
id: concept-api-runtime
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-auth
  evidence: extracted
provenance:
  extracted:
  - 726 @app.get/post/put/patch/delete route decorators were parsed under backend/src (701 unique verb+path
    pairs).
  - 27 handler.py files instantiate APIGatewayRestResolver.
  - ROUTE_PERMISSIONS is a literal dictionary with 772 verb/path authorization entries.
  - 'Cross-check 2026-09-03: every one of the 701 unique routes matches a registry entry under wildcard
    segment matching; zero routes are unmapped/fail-closed.'
  - json_response is referenced from 265 backend Python files; get_current_context from 259.
  inferred: []
---

# API Runtime Contract (Observed)

## Routing

Python APIs use AWS Lambda Powertools `APIGatewayRestResolver`. The code contains 726 literal
`@app.<verb>(path)` decorators and 27 resolver handler files. Per-domain concepts list the exact
verb/path pairs parsed from those decorators.

## Boundary helpers

`shared_utilities.api_helpers` provides `json_response`, pagination and error helpers.
`shared_utilities.models` provides `InternalModel` and `BaseResponse`. Use counts show these are
broad conventions, not proof that every route follows them.

## Identity/context

HTTP route code commonly imports `get_current_context` from shared utilities. Worker invocations
use their event/queue contracts instead; this concept does not require request context for every
Lambda trigger.

## Route authorization

`auth/custom_authorizer/route_permissions.py` contains 772 literal verb/path entries mapping routes
to coarse permissions (or sanctioned permission-less entries). The authorizer starts from DENY
after authentication and grants only after a positive route/AVP decision. Route-specific handlers
may apply additional checks.

**Coverage:** all 701 unique `@app` routes match a registry entry under the
authorizer's wildcard segment matching — no deployed route is currently unmapped. The registry has
more entries than live routes; surplus entries cover Node.js (models) routes, sub-path refinements
and retained mappings.

## What is not asserted

- A route decorator does not prove deployment unless its handler is packaged and attached by CDK.
- Helper usage is not universal compliance.
- Old API standards, response catalogs and error catalogs are not authoritative unless their claim
  is reproduced by executable helpers, route code or tests.

## Pattern anatomy

### Handler bootstrap (measured across all 28 resolver handlers)

Canonical shape (assets is the exemplar):

```python
app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)
register_health_route(app, domain=..., checks=(dynamo_table_check(...),))
from routes import (...)          # side-effect imports register routes
@api_middleware(logger, tracer, metrics)
def handler(event, context): return app.resolve(event, context)
```

Adoption (28 handlers incl. entities' views_api):

- `api_middleware`: **28/28** — the one universal element.
- Resolver + `register_exception_handlers`: 26 in `handler.py`; **nodes and schema construct the
  app in a separate `api/app.py` module** (structural variant, not a violation).
- `enable_validation=True`: 25 direct (+ the two app.py variants); **reviews explicitly opts out**
  (`APIGatewayRestResolver(enable_validation=False)`, `reviews/api/handler.py:20`) — the one
  deliberate exception.
- `register_health_route`: **24/28** — genuinely absent in `auth`, `notifications`,
  `platform_ops`, `uploads` (the non-standard-layout services).

Route registration is **side-effect imports** (each route module decorates the shared `app` at
import; schema's handler warns removing an import 404s the whole family). Import order is
load-bearing where literal and parametric paths collide (assets registers `resolve_batch` before
`resolve_asset` deliberately).

### `api_middleware` (from `shared_utilities/middleware.py`)

One decorator replacing the Powertools 3-stack (`inject_lambda_context` + `capture_lambda_handler`
+ `log_metrics(capture_cold_start_metric=True)`) **plus** request-context setup: it parses
authorizer claims into the request context (tenant, principal type/id, environment, metadata
grants) that `get_current_context()` later reads.

**Request logging is allowlist-first.** The raw API Gateway event (with the `Authorization`
header and the request body) is **not** logged by default: `log_event` defaults to `None`,
which defers to `POWERTOOLS_LOGGER_LOG_EVENT` (off unless set; read at cold start). Pass
`log_event=False` to force it off for routes whose bodies carry credentials (integrations,
webhooks). Every request instead gets one `request_completed` record built field by field in
`_access_record`: method, route **template**, status, envelope `error_code`, exception type
(when the handler raised), latency, request/response byte counts, principal type/id, tenant,
request and correlation ids, and `space_id` when the caller sent a well-formed `X-Space-Id`. It
reads no header value, query string or body field, with one exception: the `X-Space-Id` request
header, which is logged as `space_id` only when it is a well-formed Space id of at most 32
characters (anything else is left out, and the raw value is never logged); no code decides on it.
While a Space is open, or Console (id `console`), the API client sends its id as `X-Space-Id`; screens under the shell bar alone send none.
`ApiGateway.CORS_ALLOWED_HEADERS` lists it. It is a claim: the authorizer and the services do not
use it. `None` fields are dropped by the formatter.

**Redaction is the backstop.** The decorator calls
`shared_utilities.log_redaction.install_log_redaction(logger)`, which wraps the Powertools
formatter's `serialize` so every record (including child loggers and the event, when an
operator turns event logging on) is scrubbed: string values under keys ending in a credential
word (`password`, `token`, `secret`, `authorization`, `cookie`, `apiKey`, ...) and
credential-shaped text (JWTs, `Bearer`/`ApiKey` values, AWS access key ids,
`"password": "..."` inside JSON strings, `password=` in query strings) become `[REDACTED]`.
Presigned URLs are credential-shaped too: a URL whose query names a signing parameter
(`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `AWSAccessKeyId`, `Signature`,
`Key-Pair-Id`, `Policy`, `sig`) keeps scheme, host and path and becomes `...?[REDACTED]`; the
same parameters as bare `name=value` text (a signed-cookie header) are masked one by one; a URL
without them (`?timerange=...`) stays readable. Keys that hold signed URLs by definition
(`get_urls`, `signedUrl(s)`, `presignedUrl(s)`) are masked whole whatever the value type, a list
of strings under a credential key (`multiValueHeaders["Set-Cookie"]`) is masked, and
`CloudFront-Policy` / `CloudFront-Key-Pair-Id` are credential keys.
Request models type credential fields as `SecretStr` (e.g. `me` `ChangePasswordRequest`).

**X-Ray gets redacted summaries, never raw bodies.** Powertools' `capture_lambda_handler`
would put the handler's return value (the proxy response, body included) into the trace: every
presigned TAMS segment URL, and bodies so large (a 600-segment list is ~1 MB) that the segment
failed with "Message too long". Both middlewares call it with `capture_response=False` and put,
on the same `## handler` subsegment, metadata built by `shared_utilities.trace_capture` through
the same `redact` the log path uses:

- `handler_request` (`api_middleware` only): method, route template, redacted path and query
  parameters, `body_bytes`. Never headers, never the body.
- `handler_response`: status, redacted headers, `body_bytes`, and the redacted JSON body; when
  that is over `TRACE_BODY_MAX_BYTES` (4 KB) it is replaced by its shape (a list's `count` plus
  a 2-item sample, a dict's keys with list counts and strings cut to 256 chars). A non-JSON body
  is `{"type": "text", "bytes": n}`. Every summary is held under `TRACE_METADATA_MAX_BYTES`
  (8 KB). A worker's return value (`background_middleware`) is summarised the same way.
- `POWERTOOLS_TRACER_CAPTURE_RESPONSE=false` (the assets API sets it) still opts a function out:
  no `handler_response`, request summary kept; it also turns off `capture_method` response
  capture there. A disabled tracer builds nothing, and a metadata failure is swallowed.
  `capture_error` keeps the Powertools default (the exception type and message).
- `capture_method` on a route function that returns a Powertools `Response` records only the
  object's `repr` (the X-Ray SDK serializes metadata with `default=str`), never its body.

The custom authorizer cannot import the layer, so it captures nothing automatically and puts
its own `authorizer_decision` metadata (effect, principal type, context key names).

At the gateway, data trace stays on stage-wide except
`ApiGateway.NO_DATA_TRACE_RESOURCE_PATHS` (`/integrations`, `/integrations/{proxy+}`, `/me`,
`/me/{proxy+}`, `/downloads`, `/downloads/{proxy+}`, `/media`, `/media/{proxy+}`) and the
per-method `NO_DATA_TRACE_ROUTE_METHODS` (the explicit `/me/*` identity routes, and `GET` /
`POST` on `/assets/{proxy+}`, whose asset, resolve and playback-link responses carry signed
media URLs). Data trace cannot redact: API Gateway masks the `Authorization` header there, not
bodies, so routes that return signed cookies or presigned URLs are excluded instead.

### `background_middleware` (workers)

The worker counterpart sets a correlation id from the event (`detail.correlation_id`) and
follows the same logging contract: `log_event` defaults to `None` (deferring to
`POWERTOOLS_LOGGER_LOG_EVENT`) and `install_log_redaction` is applied, and the same X-Ray
contract (a redacted `handler_response` summary, no raw capture, no request summary). Worker events carry
emails and names (`UserCreated`, `TenantDeletionRequested`), so they are not logged unless an
operator turns event logging on to debug.

### Response envelope (from `api_helpers.py`)

`json_response(data, status_code, include_meta=True, convert_case=True, preserve_keys=...)`:

- Envelope is `{data, meta}` (meta carries timestamp; `include_meta=False` opts out).
- **snake_case → camelCase conversion happens at this boundary** for all dict keys;
  `preserve_keys` exempts verbatim-round-trip payloads (e.g. user metadata keys/values);
  `convert_case=False` for already-camelCase Pydantic aliasing.
- `paginated_response` adds cursor pagination (`data.items` + `pagination`); `error_response` is
  the error shape.

### Model trio (from `models.py`)

- `InternalModel` — internal snake_case domain entities.
- `BaseRequest` — wire requests; `alias_generator=to_camel` accepts camelCase payloads
  (idempotent on already-camel field names).
- `BaseResponse` — wire responses with camel aliasing.

### Typed errors (from `exceptions.py`)

14-class hierarchy under `MediaLakeError` (Validation, NotFound, Forbidden, TenantMismatch,
Conflict, RateLimited, SystemResource, RollbackFailed, Unauthorized, MethodNotAllowed,
PayloadTooLarge, UnprocessableEntity, CircuitBreakerOpen) + `ErrorCodes`;
`register_exception_handlers(app)` maps them to HTTP responses once per handler, so route code
raises types and never hand-builds error dicts.

### Health route

`register_health_route(app, domain=..., checks=(dynamo_table_check(...), ...))` registers the
static health path **before** dynamic siblings and runs deep dependency self-tests (the
post-deploy health check keys on these bands).

## Related

* relates to [Auth Service (API keys + custom authorizer)](../domains/auth/overview.md)

## Examples

Shapes verified against `shared_utilities/api_helpers.py` (`json_response`,
`error_response`); business fields are snake_case internally and converted to
camelCase at this boundary.

Success (single resource):

```json
{
  "data": { "id": "asset-01HZX4Y2K3", "displayName": "Launch teaser", "createdAt": "2026-09-04T12:00:00Z" },
  "meta": { "requestId": "5b1e2a4c-9d0f-4e6a-8b3c-7d2f1e0a9c8b", "timestamp": "2026-09-04T12:00:00Z" }
}
```

Success (list — a bare list is wrapped as `items`; cursor pagination):

```json
{
  "data": { "items": [ { "id": "asset-01HZX4Y2K3" } ], "pagination": { "nextCursor": null, "hasMore": false, "pageSize": 20 } },
  "meta": { "requestId": "5b1e2a4c-9d0f-4e6a-8b3c-7d2f1e0a9c8b", "timestamp": "2026-09-04T12:00:00Z" }
}
```

Error (`error_response`; `details` entries are `{field, message}`):

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "details": [ { "field": "displayName", "message": "String should have at most 256 characters" } ]
  },
  "meta": { "requestId": "5b1e2a4c-9d0f-4e6a-8b3c-7d2f1e0a9c8b", "timestamp": "2026-09-04T12:00:00Z" }
}
```

## How to apply — adding a route (verified shape)

One file per route under `api/routes/`, module docstring stating `METHOD /path — purpose`
(the API docs generator reads it). Shape verified against `teams/api/routes/create_team.py`:

```python
"""POST /widgets — Create a widget."""
from handler import app, tracer
from models import CreateWidgetRequest
from shared_utilities import get_current_context, json_response, parse_request_body

@app.post("/widgets")
@tracer.capture_method
def create_widget():
    ctx = get_current_context()                      # tenant + user, never parse the event
    body = parse_request_body(app, CreateWidgetRequest)  # camelCase wire -> snake_case model
    widget = _service(ctx.tenant_id).create(body, ctx.user_id)
    return json_response(widget.to_api_response(), status_code=201)
```

Request models extend `BaseRequest` (`alias_generator=to_camel`); constraints live in
`Field(...)`. Errors: raise the typed exceptions from `shared_utilities.exceptions` — the
middleware renders the `{error: {code, message, details}}` envelope.
