---
type: Domain Topic
title: Platform Ops cost reads and reconciliation
description: How the service reads deduplicated cost across publishing domains, and how the scheduled reconciler compares computed spend with the AWS bill and publishes the drift.
status: draft
owners:
- media-platform
sources:
- id: cost-routes
  title: backend/src/platform_ops/api/routes/cost.py
  resource: ../../../backend/src/platform_ops/api/routes/cost.py
- id: cost-analytics
  title: backend/src/platform_ops/api/services/cost_analytics.py
  resource: ../../../backend/src/platform_ops/api/services/cost_analytics.py
- id: cost-reconciliation
  title: backend/src/platform_ops/domain/cost_reconciliation.py
  resource: ../../../backend/src/platform_ops/domain/cost_reconciliation.py
- id: reconciler-handler
  title: backend/src/platform_ops/workers/cost_reconciler/handler.py
  resource: ../../../backend/src/platform_ops/workers/cost_reconciler/handler.py
- id: billed-spend
  title: backend/src/platform_ops/infra/billed_spend.py
  resource: ../../../backend/src/platform_ops/infra/billed_spend.py
- id: computed-spend
  title: backend/src/platform_ops/infra/computed_spend.py
  resource: ../../../backend/src/platform_ops/infra/computed_spend.py
- id: platform-constants
  title: infra/constants/_services/platform.py
  resource: ../../../infra/constants/_services/platform.py
- id: platform-console-stack
  title: infra/stacks/platform_console_service_stack.py
  resource: ../../../infra/stacks/platform_console_service_stack.py
---

# Platform Ops cost reads and reconciliation

## Overview

Every domain records the cost of what it consumed in its own store, and publishes those cost
facts to the cold tier as Iceberg tables. Platform Ops is the one service that reads across all
publishing domains, and it reads only the published tables, never another domain's operational
store.

Two questions have two surfaces:

- `GET /platform/cost` answers where the money went: spend per domain or per dimension.
- `GET /platform/cost/reconciliation` answers whether to believe that number: the latest
  comparison of computed spend with the AWS bill.

A scheduled reconciler produces that comparison. It writes nothing but metrics and a log line.

## Rules and behaviour

### Cross-domain cost read

`GET /platform/cost` needs `platform.observability:read`. It takes `from` and `to`, ISO dates
with `to` exclusive, and an optional `groupBy` of `domain` (default) or `dimension`.

- Both bounds are required. The service does not scan unbounded history.
- `to` must be after `from`, and the window may span at most 366 days.
- The read covers the caller's own tenant. The tenant is a SQL literal that the service
  validates and quotes, never string-built from request text.
- The query takes one branch per publisher database, joins them with `UNION ALL`, and keeps one
  row per `(fact_id, dimension)`, ranked by domain name. Two domains can describe the same unit
  of work, and the deterministic `fact_id` collapses them into one row.
- Only rows with cost status `PRICED` add to the amount. Other rows are counted as unpriced.
- Groups sort by amount, highest first. A null label becomes `unknown`.

The response holds `groupBy`, `from`, `to`, `currency` (always `USD`), `total`, the totals
`pricedFacts` and `unpricedFacts`, the `groups` and the `publishers`. A group has `label`,
`amount` as a decimal string, `pricedFacts` and `unpricedFacts`.

The query is not materialized, because a rollup table would be a second source of truth for
money. It takes seconds, since it runs on Athena, and the service waits up to 55 seconds for it.

When the query cannot run, the route answers `503` with `COST_STORE_UNAVAILABLE` and the cause.
The causes are no configured publisher, no workgroup, a failed or cancelled Athena execution,
or a timeout. The route never answers `200` with zeros, because a total of zero would read as
"nothing was spent". A bad `groupBy`, a missing bound or an inverted window answers `400`.

### Latest verdict

`GET /platform/cost/reconciliation` reads the reconciler's metrics from CloudWatch, because the
reconciler stores no record. It looks back 24 hours for the heartbeat `ReconciliationRuns`. With
no run in that window, the response is `status` `no_data`, with `lookbackHours` and a reason.
Otherwise, it reads the latest datapoints of `CostDriftRatio`, `CostDriftAbsolute`,
`ActionableDrift` and `DataUnavailable` and sets `status`:

| Status | Condition |
|---|---|
| `input_unavailable` | `DataUnavailable` is set. |
| `drift` | `ActionableDrift` is set. |
| `aligned` | Neither is set. |

The response also holds `lastRunAt`, `driftRatio`, `driftAbsolute`, `actionable` and
`inputUnavailable`. A metric that cannot be read is null.

### Manual run

`POST /platform/cost/reconciliation` invokes the reconciler asynchronously and answers `202`
with `status` `started`. It needs `platform.console:execute` at the edge, and the handler
requires a platform administrator, because each run costs one Cost Explorer request. The
client polls the read route until a verdict appears. With no configured function name the route
answers `503` `RECONCILER_NOT_CONFIGURED`. When the invocation is refused it answers `502`
`RECONCILER_START_FAILED`.

### Reconciler

The reconciler runs on an EventBridge schedule at minute 0 of hours 5, 11, 17 and 23 UTC. Each
run takes these steps.

1. It emits `ReconciliationRuns`, the heartbeat, before anything can fail.
2. It picks the most recent closed window. The window is `COST_WINDOW_DAYS` long, 1 day by
   default, and ends `COST_SETTLEMENT_DAYS` days before today, 2 by default. With the default
   values at any time on the 10th, the window is the whole of the 8th, in UTC. Today's cost is
   never reconciled, because AWS totals a day for hours after it ends. An `as_of` field in the
   event replaces the current time, for a manual backfill.
3. It sums computed spend from the published cost tables over that window, with the same
   deduplication as the read route.
4. It reads billed spend from Cost Explorer: `UnblendedCost` of the service named by
   `BILLED_SERVICE`, daily, in `us-east-1`. A cost allocation tag in `COST_ALLOCATION_TAG` is
   added to the filter when set.
5. It compares the two and publishes the result.

A missing input never counts as zero. Each side can be absent: no periods returned, no cost
metric, an API error, no rows, or no facts in the window. Mixed currencies on one side, or a
difference between the two sides, are also unusable. Cost Explorer's `Estimated` flag is
carried to the log and does not suppress the comparison, because it tracks month-level invoice
finalization and not the completeness of a day.

#### Verdict

| Status | Meaning |
|---|---|
| `aligned` | The absolute drift ratio is within `COST_DRIFT_TOLERANCE` (default `0.05`), or both totals are zero. |
| `computed_exceeds_billed` | Computed spend is higher, or billed spend is zero and computed spend is not. |
| `computed_below_billed` | Computed spend is lower. |
| `billed_data_missing`, `computed_data_missing` | One side has no data. |
| `currency_mismatch` | The two sides use different currencies. |

Drift is `computed - billed`. The ratio divides by the billed total, and is absent when billed
spend is zero or the currencies differ.

A verdict is actionable when computed spend exceeds billed spend. A shortfall is actionable only
when the billed figure is scoped to Media Lake by a cost allocation tag. Without a tag, the bill
is the whole account's spend on the service, so a shortfall is expected, but an excess is
always a defect. Missing data and a currency mismatch are not actionable. They set
`DataUnavailable`.

#### Metrics

| Metric | Emitted | Dimensions |
|---|---|---|
| `ReconciliationRuns` | Every run. | The function's service name. |
| `DataUnavailable` | Every run, 1 or 0. | The function's service name. |
| `ActionableDrift` | Every run that had data, 1 or 0. | The function's service name. |
| `CostDriftRatio` | When the ratio is defined. | `Service` and `Scope`. |
| `CostDriftAbsolute` | When both sides have data and agree on currency. | `Service` and `Scope`. |

The alarms read metrics with exact dimension sets, so the three alarm inputs carry only the
default dimension. The two graphing metrics carry their own dimensions in separate documents. A
run with unavailable input returns normally and logs a warning. A run with actionable drift logs
an error.

The deployment creates these alarms on the platform alarm topic. The drift alarm fires when
`ActionableDrift` has a maximum above 0 in a 24 hour period. The staleness alarm fires when
`ReconciliationRuns` sums to less than 1 in each of 8 consecutive 6 hour periods, and treats
missing data as breaching.

## Interfaces

| Route | Permission |
|---|---|
| `GET /platform/cost` | `platform.observability:read` |
| `GET /platform/cost/reconciliation` | `platform.observability:read` |
| `POST /platform/cost/reconciliation` | `platform.console:execute` |

The reconciler runs on the cost analytics reader role, which reads every publisher namespace and
cannot write to them. The API reads cost with the same read statements.

| Setting | Value |
|---|---|
| `COST_SETTLEMENT_DAYS` | 2 |
| `COST_WINDOW_DAYS` | 1 |
| `COST_DRIFT_TOLERANCE` | `0.05` |
| `BILLED_SERVICE` | `Amazon Bedrock` |
| `COST_ALLOCATION_TAG` | Empty, which gives account scope. A value must have the form `Key=Value`. |
| Schedule | Every 6 hours from 05:00 UTC. |

A setting that is not an integer or a decimal fails the function at start with a message that
names the variable. See [API](api.md) and [events](events.md).

## Errors

| Status | Code | Cause |
|---|---|---|
| `400` | `VALIDATION_ERROR` | A missing or inverted bound, a window over 366 days, an unknown `groupBy`, or no tenant. |
| `503` | `COST_STORE_UNAVAILABLE` | The Athena query could not run or did not succeed. |
| `503` | `RECONCILER_NOT_CONFIGURED` | No reconciler function name. |
| `502` | `RECONCILER_START_FAILED` | The reconciler invocation failed. |
| `403` | `FORBIDDEN` | A manual run by a caller who is not a platform administrator. |

## Limits

| Limit | Value |
|---|---|
| Cost read window | 366 days. |
| Athena wait, cost read | 55 seconds. |
| Athena wait, reconciler | 60 seconds. |
| Verdict lookback | 24 hours. |

## Related

- [Overview](overview.md)
- [API](api.md)
