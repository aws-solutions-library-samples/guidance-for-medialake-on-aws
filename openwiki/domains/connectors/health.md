---
type: Domain Topic
title: Connector health and monitoring
description: How the Connectors service scores connector health, samples queue depths, verifies delivery configuration on a schedule, and turns alarms into connector status.
status: draft
owners:
- media-platform
sources:
- id: manage-health
  title: backend/src/connectors/api/routes/manage_health.py
  resource: ../../../backend/src/connectors/api/routes/manage_health.py
- id: manage-metrics
  title: backend/src/connectors/api/routes/manage_metrics.py
  resource: ../../../backend/src/connectors/api/routes/manage_metrics.py
- id: metrics-gateway
  title: backend/src/connectors/api/metrics_gateway.py
  resource: ../../../backend/src/connectors/api/metrics_gateway.py
- id: liveness-probe
  title: backend/src/connectors/workers/liveness_probe/handler.py
  resource: ../../../backend/src/connectors/workers/liveness_probe/handler.py
- id: health-worker
  title: backend/src/connectors/workers/health/handler.py
  resource: ../../../backend/src/connectors/workers/health/handler.py
- id: integration-authorization-worker
  title: backend/src/connectors/workers/integration_authorization/handler.py
  resource: ../../../backend/src/connectors/workers/integration_authorization/handler.py
- id: integration-authorization-domain
  title: backend/src/connectors/domain/integration_authorization.py
  resource: ../../../backend/src/connectors/domain/integration_authorization.py
- id: queue-stats-worker
  title: backend/src/connectors/workers/queue_stats/handler.py
  resource: ../../../backend/src/connectors/workers/queue_stats/handler.py
- id: queue-stats-domain
  title: backend/src/connectors/domain/queue_stats.py
  resource: ../../../backend/src/connectors/domain/queue_stats.py
- id: queue-stats-gateway
  title: backend/src/connectors/infra/queue_stats_gateway.py
  resource: ../../../backend/src/connectors/infra/queue_stats_gateway.py
- id: liveness-domain
  title: backend/src/connectors/domain/liveness.py
  resource: ../../../backend/src/connectors/domain/liveness.py
- id: breaker-state
  title: backend/src/connectors/domain/breaker_state.py
  resource: ../../../backend/src/connectors/domain/breaker_state.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
- id: shared-health
  title: layers/shared-utilities/python/shared_utilities/health.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/health.py
---

# Connector health and monitoring

## Overview

Health is the answer to whether a connector's work is getting done. The service derives it from
the connector's queues, the Human Review backlog, the Worker's error rate, the age of the last
ingest and a scheduled check of the delivery configuration. A band (`healthy`, `unknown`,
`degraded`, `error`) and a separate lifecycle (whether the connector is meant to be running)
describe the result. Four mechanisms feed it: the health route, the liveness probe, the
queue-statistics sampler and the alarm-driven health worker.

## Rules and behaviour

### Health route

`GET /connectors/{connectorId}/health` reads, at request time:

- the ingestion queue's visible messages, in-flight messages and oldest message age, and the
  Tier-1 dead-letter queue's depth, from SQS;
- the Human Review backlog count;
- the realtime error rate over the last 15 minutes from the Worker's custom metrics, which
  exclude sync-origin objects;
- `last_successful_ingest` and `config_verification_failed`, written by the liveness probe.

It scores them with the shared health vocabulary (`contracts/health/health-bands.json`, bound in
`shared_utilities/health.py`). A connector whose stored status is `error` is at least in the
`error` band and carries a `connector_error` issue with its status message. A paused connector
keeps its computed band suppressed and reports its lifecycle separately. The response carries
`band`, `lifecycle`, `connectorStatus`, `metrics` (`messagesVisible`, `messagesInFlight`,
`dlqMessagesVisible`, `oldestMessageAge`, `humanReviewPending`, `realtimeErrorRate`), `issues`,
`breaker`, `lastHealthCheck` and `lastSuccessfulIngest`. An unreadable queue reads as zero. A connector
whose record carries an `authorization` marker (below) is at least in the `error` band and has an
`integration_authorization_lost` issue, with `since` set to when the authorization was lost.

`queues` lists the other dead-letter queues the record declares, as `{queueName, kind, depth}`:
the webhook queue's (`kind: hooks_dlq`, from `hooks_dlq_url`) and each declared worker function's
(`kind: function_dlq`, the name `ConnectorResourceNames.worker_function_dlq` gives, found among
`worker_function_queue_urls`). A queue that cannot be read has `depth: null` and is not scored. A
depth above zero adds a `degraded` issue `queue_dlq_backlog` naming the queue and its depth,
except while the lifecycle suppresses health (paused). A connector with none answers `queues: []`.

### Asset service circuit breaker

The `breaker` object shows the breaker state the Workers persist; see
[ingest](ingest.md#refusals-and-failures). `waiting` counts calls short-circuited since the
breaker opened, `replayAllowed` is false while it is open, and `label` is a display text.

```mermaid
stateDiagram-v2
    [*] --> closed
    closed --> open: 5 consecutive failures
    open --> half_open: 30 seconds pass
    half_open --> closed: 3 successes
    half_open --> open: a failure
```

The diagram shows the breaker's states. An open breaker rejects calls, a half-open one lets
calls through to probe recovery, and a closed one passes everything.

### Dead-letter summary

`GET /connectors/{connectorId}/dlq/summary` returns `sqsDlqDepth` (the Tier-1 queue),
`lambdaDlqDepth` (a Tier-2 queue, which provisioning does not create, so it reads zero),
`humanReviewPending`, `last24hFailed` and a `band`. `last24hFailed` is always 0. Any dead-letter
message makes the band `degraded`, regardless of count.

### Metrics routes

`GET /connectors/{connectorId}/metrics` and `GET /connectors/metrics/summary` return CloudWatch
time series for the connector or for the tenant. The query parameters are `window` (`1h`, `6h`,
`24h`, `7d` or `30d`; default `24h`) and `period`, a positive number of seconds that overrides
the window's default (60, 300, 300, 3,600 and 21,600 seconds). The series are `queueBacklog`,
`messagesSent` (objects queued), `messagesReceived`, `oldestMessageAge`, `dlqDepth`,
`dlqOldestAge`, `invocations` and `errors`. The summary adds a per-connector breakdown, combines
counts by sum and ages by maximum, and covers the tenant's first 100 connectors. The window ends
two minutes before the request, aligned to a period, so the last bucket is complete. Results are cached
for 30 seconds per warm container, and one `GetMetricData` call carries at most 450 queries.

### Queue statistics

The Storage Connectors page receives queue depths in near real time. The sampler is an SQS-fed
function in front of a debounce:

1. Each connector's EventBridge route also sends a static `{tenant_id, connector_id}` body to
   the statistics queue when an object arrives. A rule on the event bus adds `ObjectIngested`
   and the sync lifecycle events, and a second rule adds the platform's dead-letter escalation,
   replay and discard events.
2. The sampler reads the queue in batches of up to 25 with a one-second window, and collapses
   a batch to one trigger per connector.
3. A conditional write on `queue_stats_sampled_at` lets one sample through per connector per
   second. A trigger that loses the slot sets `queue_stats_trailing` and sends one delayed
   marker, after two seconds, to the same queue, which forces a sample, so the final state of a
   burst is always published.
4. A sample reads the depths of the ingestion queue and the dead-letter queues, counts pending
   Human Review items, stamps `queue_stats` on the connector item, and publishes a
   `connector.queue_stats` message with `queueDepth`, `sqsDlqDepth`, `lambdaDlqDepth`,
   `humanReviewPending` and `sampledAt` on the channel `connectors:tenant:{tenantId}`, coalesced
   per connector.

The statistics queue keeps messages for ten minutes, because the liveness probe's next sweep
supersedes anything older, while its dead-letter queue keeps them for 14 days. A queue that
cannot be read samples as zero.

### Liveness probe

The probe runs every five minutes over every connector that is not deleted, at most 500. For
each connector it:

1. **Verifies delivery.** The route must be enabled (the rule is `ENABLED`, or every EventsV2
   subscriber is `RUNNING` and not revoked), the bucket must have EventBridge notifications, and
   the bucket must exist. A failure sets `config_verification_failed` with reasons:
   `EventBridge rule is disabled or missing`, `S3 bucket notification is not configured for this
   connector` or `Cross-account read access to the source bucket failed`. An ambiguous answer
   does not flag: only a definite absence does, and access denied does not count as a failure.
   Event silence never flags a connector, because a quiet bucket is healthy.
2. **Stamps the last ingest** from the Worker's `ObjectsIngested` metric over the last two
   hours, through a metric-math search that matches the metric's extra dimensions.
3. **Advances `object_count`.** Closed five-minute windows of ingested objects, ending ten
   minutes behind the current time, are added behind the `ingest_counted_until` watermark, with a
   conditional write so no window is counted twice. A new connector starts at its creation
   time, within the metric retention of 63 days.
4. **Samples queue depths** through the same debounce slot as the sampler.
5. **Emits** a `HumanReviewBacklog` gauge per connector to `MediaLake/Connectors`, in batches
   of 20.

After the sweep, the probe publishes the domain's health gauges, re-filters stale routes (see
[routing](routing.md)) and re-evaluates `match_s3` retention (see
[versions](versions.md)). The `config-verification` gauge is `degraded` when any connector
failed verification, and the `human-review-backlog` gauge is `degraded` when any connector has
a backlog. A sweep that probed nothing publishes `unknown`, because a deployment with no
connectors has not shown that ingestion works. One connector's failure is logged and does not
stop the sweep.

### Alarm-driven status

Each connector's `Errors` alarm publishes to the connector health topic, which invokes the
health worker. An `ALARM` state sets the connector's status to `error` with the message
`Health alarm: {reason}`. An `OK` state sets it to `active` and clears the message. Any other
state is ignored. The update is conditional: a connector that is `inactive` or `deleted` is left
alone, so a manual pause is never overridden. The worker keeps `GSI2PK` in step with the status
and publishes `ConnectorHealthChanged` with `previousState`, `newState`, `newStatus`,
`alarmName` and `reason`. The connector id and tenant come from the alarm description,
`connector_id={id},tenant_id={id}`.

### Integration authorization

A connector's settings can name an integration (an `integration_reference` setting, such as a Box
connector's integration). When that integration's OAuth authorization is lost, the connector must
show "reconnect". One buffered subscription on the central bus (an SQS queue with a dead-letter queue,
read by `connector-integration-authorization` with partial-batch reporting) delivers:

- `IntegrationAuthorizationLost` from `media-lake.integrations`;
- `CredentialRotated` from `media-lake.integrations` whose `reason` is `oauth_sign_in`, meaning the
  user signed in again.

The subscription's filter is on the `reason` field (`invalid_grant`, `token_storage_failed`,
`oauth_sign_in`), so the token refresh worker's own `CredentialRotated` events do not reach it. A
record that fails is retried and then dead-lettered into the failed-message inbox.

On a loss the worker lists the tenant's connectors (GSI1, paged, deleted ones skipped) and sets
`authorization = {state: "lost", integration_id, at}` on each one whose top-level settings hold the
integration id (alone or in a list). It does not know the connector's declaration, so it matches
by value; an integration id is a generated unique value. On a sign-in it removes the marker from
each connector that carries it for that integration. Both writes are conditional on the event's
`occurred_at`: an older event never replaces or clears a newer marker, and a repeat is harmless.
Each change publishes `ConnectorHealthChanged` (`newState` `RECONNECT` or `OK`). The connector's
`status` is not changed, because its Worker keeps running on the access token until it expires.
The marker is returned on the connector's summary and detail as `authorization`
(`state`, `integrationId`, `at`) and carries no secret.

On a loss the worker also publishes `IntegrationReconnectRequired` (`media-lake.connectors`), once
per loss, whether or not any connector uses the integration. It carries the integration's id, name,
provider and signed-in account, the reason, `occurred_at`, the number of connectors that use the
integration and up to 50 of them (id and name, sorted by name). Its `event_id` is `reconnect:` plus
the loss event's id, so a redelivery of the same loss is the same notice. If the bus rejects it the
record fails and is retried; the marking is conditional, so the retry changes nothing twice. The
notifications service turns it into a notice to each tenant administrator with a link to
reconnect; see [notifications bridges](../notifications/bridges.md#integration-authorization-bridge).
Schema: `contracts/events/integration-reconnect-required.schema.json`.

One marker is kept per connector, and a "signed in again" that arrives before an older "lost" does
not undo it.

### Dead letters

A connector's Tier-1 dead-letter queue is the redrive target of its ingestion queue after three
receives. For a same-account connector it is attached to the platform escalator, which records
each arrival in the failed-message inbox; `openwiki/runbooks/runbook-operations.md` covers the
inbox. A connector has no scheduled redrive. The stack's own queues (`sync-relay`, `sync-work`,
`connector-queue-stats`, `checksum-compute`) are managed queues with a dead-letter queue, an
alarm and an escalator subscription.

### Service health route

`GET` `/connectors/health` runs a dependency self-test of the connectors table and publishes the
result as a health gauge. It requires `platform.observability:read`.

## Interfaces

- Routes: `GET /connectors/{connectorId}/health`, `GET /connectors/{connectorId}/dlq/summary`,
  `GET /connectors/{connectorId}/metrics` and `GET /connectors/metrics/summary`, in [API](api.md).
  They need `connectors:read`.
- Realtime: `connector.queue_stats` on `connectors:tenant:{tenantId}`.
- Events: `ConnectorHealthChanged` in [events](events.md).
- Metrics: the probe publishes `ConnectorsProbed`, `ConnectorsConfigDegraded` and
  `HumanReviewBacklog`; the sampler publishes `QueueStatsSampled`; the health worker publishes
  `HealthTransitions`.

## Errors

| Condition | Result |
|---|---|
| Connector not found | `404` |
| A metric read fails | The series is empty; the route answers `200`. |
| The health worker cannot update the record | The error is raised and the invocation is retried. |
| A connector is `inactive` or `deleted` when its alarm fires | The status is left unchanged. |
| An authorization event names no connector | Nothing is written and nothing is published. |

## Limits

| Limit | Value |
|---|---|
| Liveness probe schedule | 5 minutes |
| Connectors probed per run | 500 |
| Queue-statistics debounce, trailing delay | 1 second, 2 seconds |
| Queue-statistics batch | 25 messages, 1-second window |
| Error alarm | More than 5 errors in 5 minutes |
| Metric windows | 1h, 6h, 24h, 7d, 30d |
| Metric cache | 30 seconds |
| Human Review item lifetime | 90 days |

## Related

- [Overview](overview.md)
- [Ingest](ingest.md)
- [Event routing](routing.md)
- [Explorer and Debug Console](explorer.md)
- [Platform operations](../platform_ops/overview.md)
