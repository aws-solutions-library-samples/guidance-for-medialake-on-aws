---
type: Domain Topic
title: Platform Ops health observability
description: How the service composes per-domain health bands, timelines, markers, queue inventory and self-tests from CloudWatch on request, and how it caches the result.
status: draft
owners:
- media-platform
sources:
- id: observability-routes
  title: backend/src/platform_ops/api/routes/observability.py
  resource: ../../../backend/src/platform_ops/api/routes/observability.py
- id: health-service
  title: backend/src/platform_ops/api/services/health_service.py
  resource: ../../../backend/src/platform_ops/api/services/health_service.py
- id: timeline
  title: backend/src/platform_ops/domain/timeline.py
  resource: ../../../backend/src/platform_ops/domain/timeline.py
- id: time-range
  title: backend/src/platform_ops/domain/time_range.py
  resource: ../../../backend/src/platform_ops/domain/time_range.py
- id: deploy-markers
  title: backend/src/platform_ops/api/services/deploy_markers.py
  resource: ../../../backend/src/platform_ops/api/services/deploy_markers.py
- id: selftest
  title: backend/src/platform_ops/api/services/selftest.py
  resource: ../../../backend/src/platform_ops/api/services/selftest.py
- id: snapshot-cache
  title: backend/src/platform_ops/api/services/snapshot_cache.py
  resource: ../../../backend/src/platform_ops/api/services/snapshot_cache.py
- id: health-snapshot-repository
  title: backend/src/platform_ops/infra/health_snapshot_repository.py
  resource: ../../../backend/src/platform_ops/infra/health_snapshot_repository.py
- id: queue-discovery
  title: backend/src/platform_ops/infra/queue_discovery.py
  resource: ../../../backend/src/platform_ops/infra/queue_discovery.py
- id: function-discovery
  title: backend/src/platform_ops/infra/function_discovery.py
  resource: ../../../backend/src/platform_ops/infra/function_discovery.py
- id: shared-health
  title: layers/shared-utilities/python/shared_utilities/health.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/health.py
- id: metrics-gateway
  title: layers/shared-utilities/python/shared_utilities/metrics_gateway.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/metrics_gateway.py
---

# Platform Ops health observability

## Overview

The health routes answer "what was each domain's health in each time bucket", and "what is it
now". The service derives the answer from metrics that CloudWatch already holds. It records no
health history of its own, and no health read writes data that the page then displays. The
optional snapshot table only caches rendered responses.

Because the timeline, the current summary and the per-domain detail come from one composition,
the colour at the right edge of the timeline and the colour on the summary always agree.

## Rules and behaviour

### Windows and buckets

A request names a window label, or an explicit range. A range wins over a label.

| Window | Span | Bucket |
|---|---|---|
| `1h` | 1 hour | 60 seconds |
| `6h` | 6 hours | 300 seconds |
| `24h` (default) | 24 hours | 300 seconds |
| `7d` | 7 days | 3,600 seconds |
| `30d` | 30 days | 21,600 seconds |

An unknown label answers `400`, with the supported labels in the message.

An explicit range uses `from` and `to`, each an ISO-8601 time with a time zone or epoch seconds.
Both are required together. The range travels internally as the window key
`range:{startEpoch}-{endEpoch}`, so that two operators who zoom to the same range share a cache
entry. The service answers `400` for a range that:

- cannot be parsed, has no time zone, or has `from` not earlier than `to`;
- ends more than 5 minutes in the future, where a smaller overrun is clamped to now;
- spans less than 10 minutes or more than 30 days;
- starts more than 455 days ago.

The bucket for a range is the smallest of 60, 300, 900, 3,600 and 21,600 seconds that keeps the
series within 360 points and is not finer than CloudWatch retains for the range's start. Data
at 60 seconds is retained for 15 days, at 300 seconds for 63 days, and at 3,600 seconds for 455
days. The service floors the start of every window to the bucket grid, because CloudWatch
anchors its datapoints to the start time.

### Composition

`HealthComposer.compose` runs these steps for the full scope.

1. **Discover queues.** One paged `tag:GetResources` call lists every queue tagged
   `medialake:managed-queue`. The service keeps the queues whose names start with
   `{prefix}-{env}-`. The inventory is cached for 5 minutes. A role tag of `dlq` marks a
   dead-letter queue, and an untagged role is `main`.
2. **Discover functions.** One paged `tag:GetResources` call lists the functions and alarms
   tagged `medialake:domain`, filtered by the name prefix and cached for 5 minutes. The creation
   time of each function's stack comes from CloudFormation. A function with no tag is not
   attributed. A domain with no tagged function falls back to a CloudWatch name search on
   `{prefix}-{env}-{domain}`.
3. **Choose the domains.** The rows are the union of the configured domains, the domains that
   own a queue and the domains that own a tagged function, less the excluded domains.
4. **Fetch metrics.** The service sends its metric queries to CloudWatch in batches. The sweep
   covers, per domain, the errors, throttles, invocations and p95 duration of its functions and
   the domain health gauge. It also covers, per queue, depth and oldest-message age, and the
   REST API series. Results are cached for 30 seconds.
5. **Count pending failures.** For each domain, up to 200 `pending` items are counted in the
   failed-message store, with 8 domains in parallel. A failure here leaves the counts empty.
6. **Score.** Each domain is scored in each bucket and the platform row is rolled up.

The composition is cached in memory for 30 seconds per name prefix, window and scope. The scope
`API_ONLY` fetches only the REST API series and is used by `GET /platform/observability/metrics`
without a `domain`.

Datapoints older than the creation of a domain's earliest function are dropped, because
CloudWatch keys Lambda metrics by function name, and a redeployed environment would otherwise
show its predecessor's traffic.

### Scoring

Each domain and bucket is scored by `compute_health` with these signals.

| Signal | Degraded | Error |
|---|---|---|
| Oldest queued message | 300 seconds or more | More than 1,800 seconds |
| Error rate | 2% or more | More than 10% |
| Error count in the bucket | 1 or more | More than 5 in a 300 second bucket. The threshold scales in proportion to the bucket width and is at least 1. |
| Throttles | 1 or more | |
| Dead-letter queue depth | More than 0 | |
| Domain health gauge | `degraded` | `error` |

The overall band is the worst band of the issues found. The rank order is `healthy`, `unknown`,
`degraded`, `error`. The error rate is errors divided by invocations, and is zero when there
were no invocations. The domain health gauge is a metric that a domain publishes for its own
dependency checks. A `healthy` gauge adds no issue.

A bucket in which no signal produced a datapoint is `unknown`, because a function with no
invocations looks the same as a broken deployment. An absent datapoint and a measured zero are
different: a present zero counts as reported.

The platform row takes the worst band of the domains that reported in each bucket. A domain that
did not report does not contribute. A bucket in which no domain reported is `unknown`.

A row's current band is the band of its last reported bucket, because CloudWatch publishes with
a delay and the final bucket is often empty. The row's issues are those of that bucket only.
Adjacent buckets with the same band collapse into one segment, which carries a start, an end
and a bucket count.

### Markers

`GET /platform/observability/markers` returns two kinds of annotation, optionally narrowed by
`kind` to `alarm` or `deploy`. Any other value answers `400`.

- **Alarms.** One `DescribeAlarmHistory` call lists state updates in the window, at most 100.
  Only transitions into `ALARM` of alarms whose names start with the name prefix are marked. A
  marker names the domain through the alarm's tag, or through its function name, or through the
  `-reported-health` naming. An alarm that belongs to no service has no domain.
- **Deploys.** The service lists the deployment's stacks that changed at or after the start of
  the window, then reads each stack's events, 8 stacks in parallel, newest first, at most 200
  events per stack. It marks only the stack's own completion events: `CREATE_COMPLETE`,
  `UPDATE_COMPLETE`, `UPDATE_ROLLBACK_COMPLETE`, `ROLLBACK_COMPLETE` and `DELETE_COMPLETE`. A
  deploy marker has no domain. A stack whose read fails contributes no markers and is not
  remembered as having none.

Markers have their own route because the deploy read is slow and throttled. The timeline
payload keeps a `markers` key that is always an empty list. Marker results are cached for 5
minutes, and the remembered history of up to 256 stacks is reused.

### Queues

`GET /platform/observability/queues` lists every managed queue with its domain, role, dead-letter
kind and replay target. Each queue carries `depth` and `inFlight` from `GetQueueAttributes`, read
in parallel with up to 20 workers, and `oldestMessageAgeSeconds` from the last hour of
CloudWatch data. A queue that cannot be read reports null, not zero. The age lags the depth by a
few minutes, because SQS publishes it as a metric.

### Service detail

`GET /platform/observability/service/{domain}` returns, for one domain, a card per function with
these series (invocations, errors, throttles, p95 duration, concurrency) and, per queue, the depth
and oldest-age history. It lists at most 40 functions, ordered by total invocations. A domain
that is neither configured nor discovered answers `404`. `GET /platform/observability/health/{domain}`
returns the domain's band, issues, segments, queues, pending failure count and series, and
answers `404` for an unknown domain.

### Self-test

`POST /platform/observability/selftest/{domain}` calls `GET {API_BASE_URL}/{path}/health` on the
domain's own API, signed with SigV4 and with a caller proof, and reports the result. The path is
the domain name unless `OBSERVABILITY_DOMAIN_API_PATHS` maps it. A domain that is not in
`OBSERVABILITY_DOMAINS` answers `404`.

The result holds the band, the latency, the domain's checks, whether it was a cold start, the
build version and a reason.

| Outcome | Band |
|---|---|
| The domain answers with a band | The band the domain reported, resolved through the shared aliases. An unrecognized band is `unknown`. |
| The response has no band, or is malformed | `unknown` |
| `403` or `404` from the domain | `unknown`, with the reason that the domain has no health endpoint. |
| Another HTTP error, a timeout or a connection failure | `error` |
| `API_BASE_URL` is not set | `unknown` |
| The domain is `platform_ops` | `unknown`. The service does not probe itself. |

The call times out after 10 seconds. It never raises, and it never reports `healthy` unless the
domain did.

### Snapshot cache

When `HEALTH_SNAPSHOT_TABLE` is set, the timeline, health and marker payloads of the window
labels are cached across containers. Each marker kind (all, `alarm`, `deploy`) has its own entry. Custom ranges, per-domain reads, service detail and metrics
compose live.

| Setting | Value |
|---|---|
| Fresh | 30 seconds. Deploy markers: 300 seconds. |
| Served stale | Up to 600 seconds while one request refreshes. |
| Refresh lease | 45 seconds. |
| Entry lifetime | 1 hour. |
| Wait on a cold key | Up to 12 seconds, polling every 0.25 seconds. |

A request with a fresh snapshot returns it. A request with a stale snapshot tries to take the
refresh lease. The winner recomposes, stores and returns the result. The others return the stale
payload. A request with no snapshot and no lease composes, stores and returns. A request with no
snapshot that loses the lease waits for the writer's snapshot. It composes itself when the lease
disappears without a snapshot or the wait ends. A payload that is stale beyond 600 seconds is
recomposed by every request that loses the lease, and is not stored by them. Every storage
failure falls back to a live composition.

The item holds `payload` as gzipped, base64-encoded JSON, `computed_at`, `lease_until` and `ttl`.
Every payload carries `observedAt`.

## Interfaces

| Route | Notes |
|---|---|
| `GET /platform/observability/timeline` | Rows per bucket, with the platform row first. |
| `GET /platform/observability/health` | `band`, `subjects`, `pendingCapped`. Each subject has `id`, `band`, `issues` and `pendingFailures`. |
| `GET /platform/observability/health/{domain}` | One domain's detail. |
| `GET /platform/observability/service/{domain}` | Per-function and per-queue series. |
| `GET /platform/observability/markers` | Deploy and alarm markers. |
| `GET /platform/observability/metrics` | Chart series for a domain, or the REST API series with no `domain`. |
| `GET /platform/observability/queues` | The queue inventory. |
| `POST /platform/observability/selftest/{domain}` | One self-test. |

Every route needs `platform.observability:read` and takes `window`, `from` and `to`, except the
queue list and the self-test. See [API](api.md).

## Errors

| Status | Cause |
|---|---|
| `400` | An unknown window label, a `from` or `to` that breaks the range rules, or an unknown marker `kind`. |
| `403` | The caller holds no `platform.observability` scope. |
| `404` | An unknown domain. |

## Limits

| Limit | Value |
|---|---|
| Custom range | 10 minutes to 30 days, starting at most 455 days ago. |
| Points per series | 360 for a custom range. |
| Pending count per domain | 200. |
| Service detail functions | 40. |
| Functions per metric-math group | 100. |
| Alarm markers | 100. |
| Events read per stack | 200. |
| Self-test timeout | 10 seconds. |

## Related

- [DLQ inbox](dlq-inbox.md)
- [Overview](overview.md)
- [Architecture](architecture.md)
