---
type: Platform Concept
title: Service Communication Architecture (Observed State)
description: The codebase uses a hybrid communication model.
status: stable
generated: { by: "kiro", at: "2026-12-02T00:17:17.887Z" }
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T22:28:00+00:00'
sources:
- id: contracts-events
  title: contracts/events
  resource: ../../contracts/events
- id: contracts-consumers-json
  title: contracts/consumers.json
  resource: ../../contracts/consumers.json
- id: layers-shared-utilities-python-shared-utilities-service-urls
  title: layers/shared-utilities/python/shared_utilities/service_urls.py
  resource: ../../layers/shared-utilities/python/shared_utilities/service_urls.py
- id: backend-src
  title: backend/src
  resource: ../../backend/src
- id: infra-stacks
  title: infra/stacks
  resource: ../../infra/stacks
id: concept-event-driven-architecture
owners:
- media-platform
- platform-architecture
resource_refs:
- eventbridge:media-lake
relationships:
- type: relates_to
  target: integration-lineage-events
  evidence: extracted
- type: relates_to
  target: contracts/consumers.json
  evidence: extracted
provenance:
  extracted:
  - EventBridge publishers and CDK rules exist across services; contracts/events contains 28 JSON schemas.
  - shared_utilities.service_urls resolves paths for 24 services behind PLATFORM_API_BASE_URL; numerous
    backend call sites use service_url/get_base_url for synchronous cross-service HTTP.
  - Direct Lambda invoke calls exist for orchestration/provisioning in pipelines, connectors, config and
    platform_ops, plus TypeScript model adapters.
  - SQS/queue and Step Functions integrations are present in pipelines, models, connectors and other workers.
  inferred: []
---

# Service Communication Architecture (Observed State)

The codebase uses a **hybrid** communication model. It is false to describe current runtime
communication as EventBridge-only.

## EventBridge

Domain and platform code calls `publish_event`/`put_events`; CDK stacks define rules for many
`detail_type` patterns. `contracts/events/*.schema.json` provides 28 schema contracts. The
consumer registry covers selected shared contracts, not every deployed rule.

### Two buses: EventsV2 and classic

In Regions that offer it, every first-party producer publishes to one **EventsV2 Custom Event
Bus** (`EVENT_BUS_ARN`, an `event-busv2/` ARN). The publisher sets `EventGroupId` (one group
per aggregate, from each event class's `event_group_by`) and `DeduplicationId`
(sha256 of source, detail type and event id). One `UNORDERED` **bridge** subscriber forwards
every V2 event to the classic `{prefix}-{env}-events` bus, so every classic rule still receives
what it always did.

* A consumer moves to V2 through `V2QueueSubscription` (subscriber → its own SQS queue →
  Lambda). The SQS body is the same classic envelope. `BufferedSubscription` does this
  automatically where V2 applies, and then creates no classic rule.
* Graph sync and identity resolution are **FIFO** per aggregate, and their handlers stop a
  message group at its first failure (`shared_utilities.fifo_batch`). Notification bridges and
  me-erasure are `UNORDERED` to standard queues.
* Pipeline triggers are runtime `UNORDERED` subscribers to **standard** queues, and schedule
  triggers are EventBridge Scheduler schedules. Trigger queues stay standard because their
  back-pressure needs per-message `DelaySeconds`, which FIFO queues reject.
* Every app-bus consumer is built with `constructs.data.app_bus.app_bus_rule`, and every
  consumer of AWS service events with `aws_service_rule`: a V2 subscriber per target where V2
  applies, otherwise the same classic rule. AWS service events reach the V2 bus through
  `AWS::EventsV2::EventSource`s. Connector S3 events reach same-account connectors through
  runtime subscribers.
* All producers publish to V2: services, node middleware, extensions, connector functions and
  generated state machines (`StepFailureHandled` via `aws-sdk:eventbridgev2:putEvents`).
  The app-root aspect `EventsV2PublishGrantMirror` (`infra/constructs/data/eventsv2.py`) gives
  every classic app-bus `events:PutEvents` grant a V2 sibling: one on an ARN string ending
  `:event-bus/<app bus>`, and one on the bus's own `Fn::GetAtt …Arn` inside the stack that
  defines it (`bus.grant_put_events_to` in DataPlaneStack; without that sibling a publisher such
  as the DLQ escalator's `DlqEventEscalated` fails on V2 with `AccessDenied`).
  What remains classic is satellite traffic and its consumers
  (`shared_utilities.event_routing.CLASSIC_PRODUCERS`).
* Subscribers deliver the classic envelope (`EventsV2.ENVELOPE_JSONATA`), with `id` and `time`
  always present.
* In a Region without EventsV2, nothing V2 is created and everything above runs classic.

## Synchronous HTTP through the shared API Gateway

`shared_utilities.service_urls` resolves `PLATFORM_API_BASE_URL` plus service path constants for
agents, assets, collections, config, connectors, entities, models, schemas, search and other
services. Backend code contains many `service_url()`/`get_base_url()` call sites. This is explicit
cross-service request/response communication.

## Direct Lambda/AWS control-plane calls

Direct Lambda SDK calls exist where code provisions, toggles, invokes or removes runtime
resources—for example pipeline deployment/testing, connector sync/provisioning, configuration
satellites, platform cost reconciliation and TypeScript model adapters. These are not all
service-to-service business calls, but they disprove a blanket “no direct Lambda invocation” claim.

## Queues, streams and Step Functions

Workers also use SQS queues, DynamoDB streams, scheduled triggers and Step Functions execution
state/events. A directory named `workers/` does not imply EventBridge.

## A chain through three domains: Collections

The Collections redesign is the platform's longest event chain, and it follows one rule: the table
stream is the only place a Collections event is born. A Collections write changes one row. The relay
function reads the table stream, classifies each record's old and new image into events, and
publishes them with source `media-lake.collections`, the row version and stable ids, so a redelivered
record publishes the same events. Nothing in a request handler publishes them.

| Event | Consumers |
|---|---|
| `CollectionAccessChanged` (the access facts of one collection: version, path version, status, owner, parent, path, inherit, grants) | Auth projection consumer; WebSocket access-revocation function |
| `CollectionMoved` | Collections path rewrite worker |
| `CollectionItemAdded`, `CollectionItemRemoved` | Assets and Entities `collection_ids` workers; WebSocket realtime; Pipelines trigger worker; Audit |
| `CollectionRuleStateChanged` | WebSocket realtime; Pipelines trigger worker |
| `CollectionCreated`, `CollectionUpdated`, `CollectionDeleted`, `CollectionRecovered`, `CollectionPurged`, `CollectionGranted`, `CollectionGrantRevoked`, `CollectionOwnerChanged` | Audit (which records every `media-lake.*` event); `CollectionCreated` and `CollectionUpdated` also Pipelines |
| `DocumentIndexed`, `DocumentDeleted` (from Assets and Entities, with `docSeq`) | Search match worker |
| `SavedMatchHit`, `SavedMatchMiss`, `SavedMatchBackfillCompleted` (from Search) | Collections saved-match consumer |
| `EntityDeleted`, `EntityMerged`, `MemberRemoved`, `UserDeleted`, `TeamDeleted` | Collections lifecycle consumers |
| `TenantDeletionRequested` | Collections erasure sweeper; Auth projection erasure worker; Search saved-match erasure worker |

The chain feeds four projections. Collections keeps two OpenSearch indexes of its own table,
`collections-v2` (candidate ids for listing, never access) and `collection-items` (paging, sorting and
counts), written by one indexer with external versions. Auth keeps the `authz-projection` table,
written only by its consumer of `CollectionAccessChanged` with a conditional put that keeps the
newer row and a terminal tombstone for a purged collection. Assets and Entities keep a local copy of
the collections that hold each record (`collection_ids`). Search keeps one percolator index per tenant,
`saved-matches_{tenant}`, built from its saved-match table.

Four properties hold across the chain. Every consumer is idempotent and orders by a version carried
in the event (`version` and `pathVersion` for access, `itemVersion` for membership, `docSeq` for
documents, `ruleVersion` for rules), so a late or repeated event changes nothing. Rule matching never
reads the Collections table: Collections registers a rule with Search and applies the hits and misses
that come back. A document is announced after it is written, never before, so a consumer that reads the
document sees at least the announced `docSeq`. Each consumer is registered with its schema in
`contracts/consumers.json`. Two registered consumers have no component yet: the Notifications consumer of
`CollectionGranted` and the Search cleanup of `CollectionDeleted` and `CollectionPurged`. The Python and Node conformance suites feed every event a producer builds through the
schema. The full event reference is in
[Collections events](../domains/collections/events.md); the contracts are under
[contracts](../contracts/index.md).

## How to establish a specific edge

For any claimed integration, require at least one of:

1. a CDK rule/event source plus its target;
2. a schema + producer call site + consumer dispatch;
3. a resolved synchronous client call and route;
4. a queue/state-machine definition plus handler.

`contracts/consumers.json` is useful change-control metadata but is not by itself proof that a
component is deployed or that an event is delivered.

## Pattern anatomy

### The publish envelope (from `shared_utilities/events.py`)

`publish_event(event)` requires a dataclass with `source` + `detail_type` attributes (routing
fields go into the EventBridge Entry, not Detail) and injects into the detail:

- `event_id` (uuid4) and `timestamp` (UTC ISO, `Z` suffix);
- `tenant_id` from the request context **iff not already present**;
- `correlation_id` when the context carries one;
- `performed_by` via `_resolve_performed_by(ctx)` (service principals vs users).

Bus resolution: explicit arg → `EVENT_BUS_NAME` env (injected by the Lambda factory). When
`EVENT_BUS_ARN` holds a V2 ARN and no different bus is passed, the V2 transport is used
instead (see "Two buses" above). `publish_events` batches entries per `PutEvents` call. `publish_realtime` wraps the
`RealtimePublishRequested` envelope for channel-addressed WebSocket fan-out.

### The wire-name registry (`event_constants.py`)

**154 constant names** across `EventSources` (20 `media-lake.*` sources) and `EventTypes` — the
shared vocabulary CDK rules and consumers reference symbolically instead of re-typing strings.
(The authorizer keeps a deliberate local copy of its two strings to avoid a layer dependency.)

### Managed queues invert the unwatched-DLQ default (`managed_queue.py`)

The construct module records the pre-migration baseline: 27 hand-rolled DLQs, none with a
consumer and 22 without an alarm. The current infra tree has **43 `ManagedQueue` constructor call
sites and zero raw `sqs.Queue` calls outside the managed-queue implementation**. Every
`ManagedQueue`/`ManagedDeadLetterQueue` necessarily produces: a DLQ **depth alarm** on the
platform alarm topic, **discovery tags** (observability finds queues via one tagging-API call),
and a **replay-target tag** the escalator copies onto stored items ("the item knows its own way
home") — feeding the platform_ops DLQ inbox. Partial-batch failure reporting
(`report_batch_item_failures=True`) is standard at 41 SQS event-source call sites.

The depth alarm notifies only when the props name `alarm_topic`, so every managed-queue props
call passes it; `test_every_managed_queue_names_an_alarm_topic`
(`infra/tests/test_managed_queue_invariant.py`) reads every infra source with `ast` and fails a
call without it. SNS topics are built through `EncryptedTopic`
(`infra/constructs/core/encrypted_topic.py`), which always sets a KMS key and a TLS-only topic
policy; `test_no_raw_sns_topic_outside_the_construct` rejects a raw `sns.Topic(` anywhere else.
The CoreStack key policy lets `cloudwatch.amazonaws.com` use the platform key, which is what lets
alarms publish to the encrypted platform alarm topic and connector health topic.

A single-flight consumer needs a higher `max_receive_count` than the default
(`PlatformObservability.DEFAULT_MAX_RECEIVE_COUNT`, 3): Lambda throttles the extra batches the
SQS poller runs, and each throttled receive counts as a delivery. The audit archiver
(`infra/stacks/audit_service_stack.py`, reserved concurrency 1) therefore sets
`ColdTier.AUDIT_ARCHIVE_MAX_RECEIVE_COUNT` (20) on its `audit-archive` queue; at 3, busy periods
sent good audit events to the DLQ.

### Worker trigger taxonomy (synthesis of the S1–S15 verified maps)

Ten distinct trigger shapes are in production use:

1. rule → Lambda (notifications bridges);
2. rule → SQS → Lambda (the dominant shape; assets/entities/schema/search/...);
3. DynamoDB stream → Lambda (+ SQS DLQ via `on_failure`) (executions, agents, collections,
   reviews, prompts aggregate, trash purge);
4. schedule `rate()` (health probes, sweeps, purges) and cron with explicit hours
   (cost_reconciler);
5. **EventBridge Scheduler one-shot timers** (reviews SLA deadlines);
6. **CloudWatch Logs subscription** (pipelines `sfn_events_ingest`);
7. **CloudFormation custom resources** (seeders/provisioners: schema, nodes, agents, users,
   teams, indexes bootstrap, media signing keys);
8. direct Lambda invoke from API routes (`deploy_pipeline`, ECS dispatcher);
9. **Step Functions task states** (templates import/rollback, satellite manager);
10. **runtime-provisioned per-target Lambdas** (satellite redrive/ingest, per-pipeline triggers
    built by CodeBuild).

A `workers/` directory name proves none of these — the trigger must be read from CDK (or the
provisioner), which is why every domain concept's trigger map cites its stack.

## Related

<!-- openwiki: broken internal link [../integrations/integration-lineage-events.md] file "../integrations/integration-lineage-events.md" does not exist. Fix the href or restore the target, then delete this comment. -->
* relates to [Integration: Lineage and metadata projection](../integrations/integration-lineage-events.md)

## Examples

A `publish_event` PutEvents entry (envelope fields verified in
`shared_utilities/events.py`: `event_id`, `timestamp`, and `correlation_id` are injected,
`tenant_id` is injected only if absent from the payload, `performed_by` is
resolved from the request context):

```json
{
  "Source": "media-lake.assets",
  "DetailType": "AssetCreated",
  "EventBusName": "<prefix>-<env>-events",
  "Detail": {
    "event_id": "5b1e2a4c-9d0f-4e6a-8b3c-7d2f1e0a9c8b",
    "timestamp": "2026-09-07T20:01:32Z",
    "tenant_id": "t-0a1b2c3d",
    "correlation_id": "c9d8e7f6-a5b4-4c3d-9e2f-1a0b9c8d7e6f",
    "performed_by": "user-789",
    "asset_id": "asset-01HZX4Y2K3"
  }
}
```

Schema-governed payload examples for every contracted event are generated
<!-- openwiki: broken internal link [../contracts/index.md] file "../contracts/index.md" does not exist. Fix the href or restore the target, then delete this comment. -->
into each contract document under [/contracts/](../contracts/index.md).

## How to apply (verified shapes)

Publishing — always the shared helper (envelope injection documented above; raw
`put_events` calls skip the envelope injection — do not add more):

```python
from dataclasses import dataclass
from shared_utilities.events import publish_event

@dataclass
class WidgetCreated:                      # dataclass with source + detail_type attrs;
    source = "media-lake.widgets"         # all other fields serialize into detail
    detail_type = "WidgetCreated"
    widget_id: str = ""
    tenant_id: str = ""

publish_event(WidgetCreated(widget_id=widget.id, tenant_id=ctx.tenant_id))
# event_id / correlation_id / performed_by injected; tenant_id injected iff absent
```

Consuming — infra declares a `ManagedQueue` (never raw `sqs.Queue`; gives the DLQ + alarm
policy), verified against `uploads_service_stack.py`:

```python
correlate_mq = ManagedQueue(self, "AssetRegistered",
    ManagedQueueProps(name="uploads-asset-registered", ...))
# EventBridge rule (source/detail-type match) -> correlate_mq.queue -> worker Lambda
```

New event names register in `shared_utilities/event_constants.py` (154 entries); contracted
events also get a JSON Schema in `contracts/events/` and a consumers.json entry.

## Direct `put_events` callers

Most domains publish only through `publish_event`. These call sites build their own `PutEvents`
entries, so the helper's envelope injection does not apply to them:

- the custom authorizer's audit emitter (`backend/src/auth/custom_authorizer/audit_emitter.py`);
- agents (`backend/src/agents/domain/ingest_effects.py`,
  `backend/src/agents/workers/tenant_deprovision/handler.py`);
- satellite provisioning (`backend/src/config/workers/satellite_manager/provision.py`);
- the model location agent (`backend/src/models/runtime/location_code/modelctl_agent/handler.py`);
- the pipeline trigger worker (`backend/src/pipelines/workers/trigger/handler.py`);
- the webhooks adapter (`backend/src/webhooks/infra/aws_adapters.py`).
