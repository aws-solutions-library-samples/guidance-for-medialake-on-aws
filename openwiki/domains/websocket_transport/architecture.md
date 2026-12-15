---
type: Domain Reference
title: WebSocket transport architecture
description: The components of the WebSocket transport, what triggers each of them, the table it
  uses, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- stack:WebsocketTransportStack
sources:
- id: websocket-transport-stack
  title: infra/stacks/websocket_transport_stack.py
  resource: ../../../infra/stacks/websocket_transport_stack.py
- id: websocket-api-construct
  title: infra/constructs/edge/websocket_api.py
  resource: ../../../infra/constructs/edge/websocket_api.py
- id: backend-handlers
  title: backend/src/websocket_transport/ws/handlers.py
  resource: ../../../backend/src/websocket_transport/ws/handlers.py
- id: backend-fanout-handler
  title: backend/src/websocket_transport/ws/fanout_handler.py
  resource: ../../../backend/src/websocket_transport/ws/fanout_handler.py
- id: backend-access-revocation
  title: backend/src/websocket_transport/ws/access_revocation.py
  resource: ../../../backend/src/websocket_transport/ws/access_revocation.py
- id: backend-registry
  title: backend/src/websocket_transport/transport/registry.py
  resource: ../../../backend/src/websocket_transport/transport/registry.py
provenance:
  extracted:
  - 'placeholder'
  inferred:
  - The components, triggers and stores of the WebSocket transport service.
---

# WebSocket transport architecture

## Components

```mermaid
flowchart LR
    client[Web application] --> api[WebSocket API]
    api -- $connect --> authz[Token authorizer]
    api -- $connect --> connect[Connect function]
    api -- $disconnect --> disconnect[Disconnect function]
    api -- $default --> default[Default function]
    connect --> table[(websocket-connections)]
    disconnect --> table
    default --> table
    default --> hooks[Subscribe-authorizer hooks]
    hooks -. read .-> proj[(authz-projection)]
    bus -- CollectionAccessChanged --> revq[[access-revocation queue]]
    revq --> revoke[Access-revocation function]
    revq --> revdlq[[Dead-letter queue]]
    revoke --> table
    revoke -. read .-> proj
    bus{{Event bus}} -- rule --> queue[[realtime-fanout queue]]
    queue --> fanout[Fan-out function]
    queue --> dlq[[Dead-letter queue]]
    fanout --> table
    fanout -- post to connection --> api
```

The diagram shows the three route functions and the authorizer behind the API, the hooks that run
inside the default function, and the queue-driven fan-out function that writes back through the
API. The `comments` hook reads an assets table that the deployment does not provide, so the diagram omits it.

The service is deployed by `WebsocketTransportStack`, which creates the table, the queue and the
fan-out function, and by the `WebSocketApi` construct, which creates the API, its stage and the
four route-side functions. The API stage is named after the environment and deploys
automatically. The fan-out function and the three route functions use the same code package,
`backend/src/websocket_transport`, with different handlers.

## Functions

| Function | Handler | Trigger | Purpose |
|---|---|---|---|
| `{prefix}-{env}-ws-authorizer` | Inline code | `$connect`, with identity source `route.request.querystring.token` | Verify the Cognito access token and pass the user and tenant on. |
| `{prefix}-{env}-ws-connect` | `ws.handlers.connect` | `$connect` | Store the connection and the user map row. |
| `{prefix}-{env}-ws-disconnect` | `ws.handlers.disconnect` | `$disconnect` | Remove the connection's subscriptions, then its rows. |
| `{prefix}-{env}-ws-default` | `ws.handlers.default_handler` | `$default` | Handle `heartbeat`, `subscribe` and `unsubscribe`. |
| `{prefix}-{env}-realtime-fanout` | `ws.fanout_handler.handler` | The `realtime-fanout` queue, batch size 10, partial batch failures reported | Deliver envelopes to subscribed connections. |
| `{prefix}-{env}-websocket-access-revocation` | `ws.access_revocation.handler` | The `websocket-access-revocation` queue, fed by a rule on `CollectionAccessChanged` from `media-lake.collections`. Batch of 10, at most 5 concurrent invocations, partial batch failures reported. | Remove a collection subscription whose user cannot read the collection any more. |

## Modules

| Package | Contents |
|---|---|
| `transport/` | Channel parsing and key layout, the subscription registry, the authorizer and its hook registry, envelope parsing and coalescing, and the fan-out send loop. |
| `ws/` | The route handlers, the connection repository, subscribe and unsubscribe handling, the fan-out handler and the access-revocation handler. |
| `authz/` | One subscribe-authorizer hook per channel domain: `executions`, `dashboard`, `collections`, `comments`, `notifications`. `register_all` registers them when the default handler is imported. |

`fan_out` in `transport/fanout.py` shapes a payload with the executions lens when no `shape` is given. The deployed fan-out handler passes an identity shape, so payloads reach subscribers as the producer built them.

## Stores

| Store | Use |
|---|---|
| `websocket-connections` table | See [overview](overview.md#data-model). |
| `realtime-fanout` queue and its dead-letter queue | Buffer for envelopes. |
| `authz-projection` table (read) | The `collections` hook and the access-revocation function, by its deterministic name. Owned by [Auth](../auth/overview.md). |
| config table (read) | The `collections` hook and the access-revocation function, by its deterministic name, for the tenant setting `collections.tenant_wide_grants_enabled`. Owned by [Tenants](../tenants/overview.md). |
| `websocket-access-revocation` queue and its dead-letter queue | Buffer for `CollectionAccessChanged`, with a dead-letter alarm. |

## Related

- [Overview](overview.md)
- [Events](events.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
<!-- generated:facts:end -->
