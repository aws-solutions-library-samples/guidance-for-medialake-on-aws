---
type: Domain Topic
title: Connector event routing
description: How a bucket's S3 events reach a connector's queue through an EventBridge rule or EventsV2 subscribers, and how routes are re-filtered when the event pattern changes.
status: draft
owners:
- media-platform
sources:
- id: route-refilter
  title: backend/src/connectors/domain/route_refilter.py
  resource: ../../../backend/src/connectors/domain/route_refilter.py
- id: connector-routes
  title: backend/src/connectors/infra/connector_routes.py
  resource: ../../../backend/src/connectors/infra/connector_routes.py
- id: cross-account-connector
  title: backend/src/connectors/infra/cross_account_connector.py
  resource: ../../../backend/src/connectors/infra/cross_account_connector.py
- id: provisioner
  title: backend/src/connectors/api/provisioner.py
  resource: ../../../backend/src/connectors/api/provisioner.py
- id: liveness-probe
  title: backend/src/connectors/workers/liveness_probe/handler.py
  resource: ../../../backend/src/connectors/workers/liveness_probe/handler.py
- id: event-source
  title: backend/src/connectors/infra/connector_event_source.py
  resource: ../../../backend/src/connectors/infra/connector_event_source.py
- id: event-constants
  title: layers/shared-utilities/python/shared_utilities/event_constants.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/event_constants.py
- id: connectors-service-stack
  title: infra/stacks/connector_service_stack.py
  resource: ../../../infra/stacks/connector_service_stack.py
---

# Connector event routing

## Overview

A connector hears about its bucket through S3's EventBridge notifications. Provisioning enables
those notifications on the bucket and creates a route that selects the connector's bucket and
prefix and delivers the events to the connector's ingestion queue. Where the deployment runs
EventsV2, a same-account connector uses EventsV2 subscribers. Everywhere else it uses a rule on
the default bus of the connector's Region.

## Rules and behaviour

### The event pattern

One builder, `build_s3_event_pattern`, produces the pattern for every path: the classic rule,
the satellite rule, the re-filter and the EventsV2 subscriber filter. The pattern selects:

- `source` equal to `aws.s3`;
- `detail.bucket.name` equal to the connector's bucket;
- when the connector has a prefix, `detail.object.key` that starts with it;
- `detail-type` in the shared list `S3_CONNECTOR_DETAIL_TYPES`: `Object Created`,
  `Object Deleted`, `Object Restore Initiated`, `Object Restore Completed`,
  `Object Restore Expired`, `Object Tags Added`, `Object Tags Deleted`,
  `Object Storage Class Changed`, `Object Access Tier Changed`, `Object ACL Updated`,
  `Object Annotation Created` and `Object Annotation Removed`.

A connector created with `partIngest` adds `Object Multipart Upload Part Created` and
`Object Multipart Upload Aborted`. The shared EventsV2 `aws.s3` event source admits only the
shared list, so widening it would put every part upload of every bucket in the Region on the
bus. A `partIngest` connector therefore always gets a classic rule on the default bus.

The pattern selects by bucket and prefix. The connector's prefix filter, which can include
patterns and exclude patterns, is applied by the Worker; see [ingest](ingest.md).

### Classic rule

A classic route is one rule named `{prefix}-{env}-connector-{shortId}-rule` on the default bus,
with two targets:

- the ingestion queue, which receives the S3 event as sent;
- the queue-statistics trigger queue, which receives a static
  `{detail: {tenant_id, connector_id}}` body so the live queue gauge updates when objects
  arrive. The target exists only when the trigger queue is in the connector's account and
  Region.

The ingestion queue's resource policy allows `sqs:SendMessage` from rules whose ARN matches the
connector's rule name.

### EventsV2 subscribers

A same-account connector in the bus Region gets one subscriber per target, named after the rule:

- `{rule}` delivers the classic envelope to the ingestion queue, so the Worker's body shape does
  not change. A JSONata transformer rebuilds `version`, `id`, `time` and `resources` and merges
  the event data.
- `{rule}-stats` delivers the same static body as the classic statistics target.

Both subscribers are unordered, because the queues are standard queues. They retry up to 185
times over 24 hours, log errors with the payload on error only, and write failure records to the
connector route dead-letter queue. The delivery role, assumed by EventBridge, may send messages
only to `{prefix}-{env}-connector-*` queues, the statistics queue and the route dead-letter
queue. The bus applies one subscriber create, update or delete at a time, so the provisioner
retries `ConcurrentModificationException`, throttling and too-many-requests answers with jittered
backoff for up to 120 seconds. Creating a subscriber that already exists adopts it.

In a Region without EventsV2, the stack creates neither the delivery role nor the route
dead-letter queue, and every connector uses a classic rule.

### Satellite routes

A satellite connector's route, queues, Worker and role are all created in the satellite account,
through its provisioning role. The route is a classic rule on the default bus of the satellite
Region. Its queue-statistics target is omitted, because that queue is in the primary account.

### Enabling and disabling intake

Pausing a connector disables the event source mapping between its ingestion queue and its
Worker; the route stays in place, so events accumulate on the queue. The mapping lives where the
Worker lives:

- Same account and Region: a client for the primary Region.
- Same account, another Region: a client for the connector's `deployment_region`.
- Satellite: a client built from the satellite's provisioning role and external id, read from
  the satellite directory. When the satellite cannot be resolved, the toggle falls back to a
  client in the primary account.

The toggle uses the stored mapping UUID, so no listing call is needed. A mapping that is creating,
enabling, disabling or updating reports `pending`.

### Re-filtering routes

Two causes re-apply a connector's pattern:

- A route is built from the connector's bucket and prefix settings, which are immutable, so a
  connector update does not re-apply the pattern. The key filter (`prefixFilter`) is applied by
  the Worker, not by the route.
- A change to the shared pattern itself. Each connector records `route_pattern_version`, the
  version of `build_s3_event_pattern` its route was built with. The current version is 2. A
  record with no version counts as 0, so every connector provisioned before a pattern change is
  stale.

The liveness probe re-filters stale routes, at most 20 per five-minute run. Where the route is:

| Location | Condition | Action |
|---|---|---|
| `v2` | The record has subscriber ARNs. | `UpdateSubscriber` with the new filter on each subscriber. |
| `classic` | A rule name, in the primary account. | `PutRule` in the rule's Region. |
| `remote` | A rule name, in another account. | Assume the satellite's provisioning role as `ml-route-refilter`, then `PutRule` in that account and Region. |
| `external` | Another account or Region, with no rule name. | Mark `route_pattern_stale` only. |
| `none` | No route. | Skip. |

The probe reads the satellite's role and external id from the satellite directory, including a
satellite that is not active. When the satellite is unknown, the role cannot be assumed, or
`PutRule` is refused, the connector keeps `route_pattern_stale`, the probe logs a warning and
emits the `RouteRefilterDenied` metric, and the sweep continues. Denied connectors are tried
after the others, so they cannot use up the run's budget. Any other failure counts toward
`ConnectorRouteRefilterFailed` and is retried on the next run. A success stores the current
version and removes `route_pattern_stale`. The probe role holds `sts:AssumeRole` on
`*MediaLakeTrustRole` and `*MediaLakeExecutionRole`, the same patterns as the API role.

A first-part-intake connector keeps its multipart event types across a re-filter, because the
reconcile rebuilds the pattern from the record's `part_ingest` flag.

## Interfaces

- `PATCH /connectors/{connectorId}`, `POST /connectors/{connectorId}/enable` and `/disable`
  change a route or its intake, described in [lifecycle](lifecycle.md).
- Metrics: `ConnectorRoutesRefiltered`, `ConnectorRouteRefilterFailed` and
  `RouteRefilterDenied`, in the `MediaLake` namespace of the liveness probe.
- Records: `event_bridge_rule_name`, `event_bridge_subscriber_arns`, `route_pattern_version` and
  `route_pattern_stale` on the connector item.

## Errors

| Failure | Effect |
|---|---|
| A subscriber cannot be created | Provisioning fails and rolls back. See [provisioning](provisioning.md). |
| A subscriber cannot be deleted | Logged; the sweeper removes it at teardown. |
| A mapping is changing state | `409 CONNECTOR_TRIGGER_PENDING` from the pause and resume routes. |
| A remote route cannot be re-filtered | The connector keeps `route_pattern_stale`; `RouteRefilterDenied` is emitted. |

## Limits

| Limit | Value |
|---|---|
| Pattern version | 2 |
| Routes re-filtered per liveness run | 20 |
| Subscriber retry attempts, event age | 185, 24 hours |
| Subscriber serialisation retry budget | 120 seconds |

## Related

- [Overview](overview.md)
- [Provisioning](provisioning.md)
- [Ingest](ingest.md)
- [Health and monitoring](health.md)
- [Satellite Regions](../../concepts/satellite-regions.md)
