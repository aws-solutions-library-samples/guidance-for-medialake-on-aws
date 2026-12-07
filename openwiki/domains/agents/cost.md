---
type: Domain Topic
title: Agent cost facts and invocations
description: How model usage becomes priced cost facts, how facts age from the hot tier to the cold tier, and how cost reports and invocation lists are read.
status: draft
owners:
- media-platform
sources:
- id: agents-cost-domain
  title: backend/src/agents/domain/cost.py
  resource: ../../../backend/src/agents/domain/cost.py
- id: agents-ingest-effects
  title: backend/src/agents/domain/ingest_effects.py
  resource: ../../../backend/src/agents/domain/ingest_effects.py
- id: agents-cost-facts-repository
  title: backend/src/agents/infra/cost_facts_repository.py
  resource: ../../../backend/src/agents/infra/cost_facts_repository.py
- id: agents-cost-routes
  title: backend/src/agents/api/routes/cost.py
  resource: ../../../backend/src/agents/api/routes/cost.py
- id: agents-invocation-routes
  title: backend/src/agents/api/routes/invocations.py
  resource: ../../../backend/src/agents/api/routes/invocations.py
- id: agents-pricing-worker
  title: backend/src/agents/workers/pricing_worker/logic.py
  resource: ../../../backend/src/agents/workers/pricing_worker/logic.py
- id: agents-cost-fact-archiver
  title: backend/src/agents/workers/cost_fact_archiver/handler.py
  resource: ../../../backend/src/agents/workers/cost_fact_archiver/handler.py
- id: agents-invocations-projector
  title: backend/src/agents/workers/invocations_projector/handler.py
  resource: ../../../backend/src/agents/workers/invocations_projector/handler.py
- id: agents-pricing-client
  title: backend/src/agents/infra/pricing_client.py
  resource: ../../../backend/src/agents/infra/pricing_client.py
---

# Agent cost facts and invocations

## Overview

The agents service records the cost of the model calls that its runs make. Each call becomes a
cost fact in the agents table, priced with the rates of the models service. A fact lives in the
hot tier for a short window, and is merged into the agents cold namespace before the hot copy
disappears. A run is also one invocation, and the invocation reads span three tiers of storage.

## Rules and behaviour

### Recording and pricing a fact

The ingest of a batch turns each `usage` entry into one cost fact. The fact records the tenant,
the time of the call, the provider model identifier, the input and output token counts, the
agent, the model profile and the run as the invocation. The provider is `bedrock` and the source
service is `agents`. The fact identifier is derived from the tenant, the run and the call, so a
redelivered batch bills once.

The service prices a fact with the per-1,000-token rate of the provider model that answered,
whatever the status of the model profile is. The rates come from the models service pricing route, read
through a cached client.

| Price status | Meaning |
|---|---|
| `priced` | A rate covered the model; the fact has a cost and a currency. |
| `unpriced` | No rate was available at ingest. |
| `price-unavailable` | No rate was found within the retention window. |

A run keeps a usage summary: input tokens, output tokens, cost, currency and a flag for pending
prices. A priced batch adds to it.

### Repricing

The pricing worker runs every hour. It scans the unpriced facts and prices each one that the
current rates cover. A fact that is still unpriced 7 days after it occurred is marked
`price-unavailable`, the worker stops retrying it, and the worker emits a metric that drives an
alarm.

### Tiers

| Tier | Holds | Lifetime |
|---|---|---|
| Hot | `COSTFACT#{factId}` items in the agents table | `cost_retention.hot_days`, 7 days by default and 1 to 35 days |
| Cold | The agents cost namespace in the Iceberg tables | `cost_retention.cold_days`; 0 means never expire |

The cold tier is the durable record. A fact leaves the hot tier on its time to live. The table stream delivers the removal with the
last image of the row. The cost-fact archiver merges that image into the cold namespace before
anything else drops it, so expiry is a tiering step and not a deletion. A removal of any other
item type is ignored. A failure is reported for redelivery, and a record that keeps failing
lands in the dead-letter queue. An erased tenant's removal is dropped (see [workers](workers.md)).

### Cost reports

`GET /agents/{agentId}/cost` and `GET /agents/cost` read the hot window only. They take
`from` and `to`. The answer holds the report fields and the older summary fields side by side.

| Field | Meaning |
|---|---|
| `period` | The `from` and `to` that were asked for, cut to their first 10 characters (the date). A bound that was not given is absent. |
| `totals` | `inputTokens`, `outputTokens`, `cost`, `currency`, `unpricedFacts` and `priceUnavailableFacts`. |
| `byAgent`, `byModel` | The cost and tokens per agent and per model profile, largest cost first. |
| `currencyConflicts` | The currencies that were not blended into the total. |
| `total`, `currency`, `factCount`, `unpricedCount`, `dimensions`, `window`, `from`, `to` | The summary fields, with amounts as strings. `window` is always `hot`. The agent route adds `agentId`. The tenant route adds `agentCount` and `agents`, one row per agent with `agentId`, `count`, `amount` and `unpriced`, largest amount first. |

Each route reads one page of the hot facts: at most 500 for one agent, newest first, and at most 2,000 for the tenant. The tenant route applies `from` and `to` after it reads that page, so a tenant with more facts than that gets a partial report with no marker. An unpriced or price-unavailable fact is counted and never summed as zero. A fact in a second
currency is named in `currencyConflicts` and not added. The report currency is the currency of
the earliest priced fact. Token counts include unpriced facts.

### Invocations

One run is one invocation, keyed by the run identifier. The invocation routes answer the same
row for every tier, built from the conformed invocation fact.

| `tier` | Source | Notes |
|---|---|---|
| `hot` (default) | The run list in the agents table | Immediate and strongly consistent. |
| `recent` | The invocations search index, fed by the invocations indexer | Refused with `400` when the environment has no search endpoint. |
| `archive` | The Iceberg export, through the archive reader function | An Athena scan. Refused with `400` when the reader is not configured. |

`GET /agents/invocations/recent` lists across the agents of the tenant, `GET
/agents/{agentId}/invocations` lists one agent's, and `GET /agents/invocations/{invocationId}`
reads one. `limit` defaults to 50 and a value outside 1 to 200 is refused, not clamped. `from`
and `status` filter. Escalation to a slower tier is the caller's choice.

Three workers keep the tiers current. The stream dispatcher sends each insert or modify of a
run row that names an agent to the projector and the indexer. The projector maps the run to the
conformed fact and queues it. The archiver drains the queue into one idempotent merge into the
cold export. The indexer writes the fact into the search index. A run's lifecycle status and
its outcome can disagree, such as a `completed` run whose outcome is `error`, so the conformed
status is derived from both.

## Interfaces

| Route | Permission |
|---|---|
| `GET /agents/cost`, `GET /agents/{agentId}/cost` | `agents:read` |
| `GET /agents/invocations/recent`, `GET /agents/invocations/{invocationId}`, `GET /agents/{agentId}/invocations` | `agents:read` |

## Limits

| Limit | Value |
|---|---|
| Hot window for cost facts | 7 days by default, 1 to 35 |
| Unpriced fact retry window | 7 days |
| Invocation page size | 50 by default, 200 at most |
| Facts read by one cost report | 500 for an agent, 2,000 for a tenant |

## Related

- [Runs](runs.md)
- [Workers](workers.md)
- [Deployment](deployment.md)
- [Models](../models/overview.md)
