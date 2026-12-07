---
type: Runbook
title: Operating TAMS store webhooks for webhook-mode connectors
description: How to find and delete a store webhook a Media Lake TAMS connector left behind, by its medialake.* tags or its URL, how to rotate a connector's webhook key, and what the store's error status and the connector's degraded and activation_failed states mean.
status: stable
generated:
  by: kiro/claude-opus-4.8
  at: '2026-11-10T12:00:00+00:00'
verified:
- by: process:code-review
  at: '2026-11-10T12:00:00+00:00'
sources:
- id: tams-worker-webhook
  title: TAMS 1.0.0 worker store-webhook lifecycle
  resource: ../../extensions/connectors/tams/1.0.0/src/webhook.py
- id: tams-worker-webhook-2-4-0
  title: TAMS 1.0.0 worker store-webhook filters
  resource: ../../extensions/connectors/tams/1.0.0/src/webhook.py
- id: tams-translator-2-4-0
  title: TAMS 1.0.0 translator (store events to TAMS events)
  resource: ../../extensions/connectors/tams/1.0.0/src/translator.py
- id: connectors-webhook-lifecycle
  title: connectors webhook lifecycle rules
  resource: ../../backend/src/connectors/domain/webhook_lifecycle.py
- id: connectors-webhook-routes
  title: connectors webhook activate and rotate routes
  resource: ../../backend/src/connectors/api/routes/manage_webhook.py
- id: tams-connector-readme
  title: TAMS connector README
  resource: ../../extensions/connectors/tams/README.md
provenance:
  extracted:
  - The TAMS 1.0.0 worker registers the store webhook with the tags medialake.deployment, medialake.tenant_id, medialake.connector_id and medialake.role = connector-webhook, header x-api-key, and sends the whole configuration, the key and the tags on every PUT.
  - A check repairs a missing webhook (register again), an error one (PUT created), a disabled one while the connector is not paused, and any changed field; two failed checks in a row make the subscription degraded.
  - Rotation writes the new key and the old key's grace end in one PutSecretValue; the store is switched at the first check at least 90 s later; the grace is 90 + 2 × reconcileIntervalMinutes × 60 + 1800 seconds; a key is rotated automatically once it is 30 days old.
  - POST /connectors/{id}/webhook/rotate answers 202 and refuses 409 WEBHOOK_NOT_ACTIVE without a working webhook, or 409 WEBHOOK_TRANSITION_IN_PROGRESS during a transition.
---
# Operating TAMS store webhooks for webhook-mode connectors

A TAMS connector with **How new media is found** set to **Webhook from the
store** (`ingestMode: webhook`) registers one webhook in the TAMS store. The store posts to the
connector's own address on the Media Lake hooks API, and the connector observes the source the
store named.
Behaviour: [connectors domain](../domains/connectors/overview.md) and the TAMS connector README
(`extensions/connectors/tams/README.md`).

This runbook is for a Media Lake operator, and for the store owner when Media Lake can no
longer reach its own webhook.

## What Media Lake registers in the store

The worker (`extensions/connectors/tams/1.0.0/src/webhook.py`) registers one webhook per
connector:

| Field | Value |
|---|---|
| `url` | the connector's endpoint, `{hooks base URL}/hooks/{endpoint id}` (the endpoint id starts `whk_`) |
| `api_key_name` | `x-api-key` |
| `api_key_value` | the connector's key, from its key secret `{prefix}-{env}/{tenantId}/connector/{connectorId}/webhook-key`. The store's `GET` never returns it |
| `events` | `flows/segments_added`, `flows/segments_deleted`, `flows/updated`, `flows/deleted`, `sources/updated`, `sources/deleted` |
| `source_ids`, `flow_ids` | the watched Sources and their Flows |
| `accept_get_urls` | `[]` |
| `tags` | `medialake.deployment` (`{resource_prefix}-{environment}`), `medialake.tenant_id`, `medialake.connector_id`, `medialake.role` = `connector-webhook` |
| `status` | `created` (receiving), or `disabled` while the connector is paused |

Every `PUT` the worker sends carries the whole configuration, the key and the tags, because the
store's `PUT` resets every omitted property and tag. A store client that `PUT`s the webhook
without them drops the key or the tags; the connector's next check puts them back.

### Filters and events

The worker (`extensions/connectors/tams/1.0.0/src/webhook.py`) registers the same webhook
with three differences:

| Field | Value |
|---|---|
| `events` | all eight store event types: the six above plus `flows/created` and `sources/created` |
| `source_ids` | the union of every watched source's scope Sources: the watched Source and the member Sources the last complete renditions snapshot read (stored on the source's `SOURCESTATE#` row as `renditions_scope_source_ids` by `PUT /connectors/{id}/sources/{ref}/scope`) |
| `flow_ids` | absent. The store matches an absent filter and never an empty list, so the flow filter is left out and the worker maps each delivery to its watched sources itself |

A check reports `flow_ids` as drift only when the store webhook has one, and it compares the
`source_ids` filter against the scope Sources. A new member Source therefore reaches the
filter at the first snapshot that reads it, followed by a filter sync.

The worker does not read the store for a delivery. Its translator
(`extensions/connectors/tams/1.0.0/src/translator.py`) publishes each delivery at once as one
TAMS event per watched source it concerns, on the platform bus with source
`media-lake.connectors`:

| Store event | Media Lake event |
|---|---|
| `flows/segments_added` | `TamsFlowSegmentsAdded` |
| `flows/segments_deleted` | `TamsFlowSegmentsDeleted` |
| `flows/created`, `flows/updated`, `flows/deleted` | `TamsFlowCreated`, `TamsFlowUpdated`, `TamsFlowDeleted` |
| `sources/created`, `sources/updated`, `sources/deleted` | `TamsSourceCreated`, `TamsSourceUpdated`, `TamsSourceDeleted` |

The pipelines of the **TAMS Default Pipelines** package (installed from Templates) process
these events; without the package they are published and nothing acts on them. Signals to read:
`TamsEventsPublished{Kind}`, `TamsEventsFannedOut` (a delivery that concerned several watched
sources) and `TamsEventsUnmatched` (one that concerned none, for example a Source no watched
source has read yet). A source whose event the bus refused shows `EVENT_PUBLISH_FAILED` and is
retried by SQS; the contracts are in `openwiki/contracts/` (`tams-*.md`).

## Find and delete a leftover store webhook

Media Lake deletes its store webhook when the connector is switched back to **Check on a
schedule** or deleted. It cannot when:

- the store was unreachable at the delete (the delete makes one store call, bounded at 10 s and
  not retried);
- the provisioning worker never ran after a connector delete (logged as
  `webhook_deactivate_dispatch_failed`);
- the deployment was torn down: the DeprovisionStack sweeper deletes the hooks queues, the event
  source mapping and the key secret, but it cannot reach the store.

In each case the connector's endpoint is revoked or gone, so the store's next delivery is refused, the store
marks the webhook `error`, and it stops posting. The webhook stays in the store until someone
deletes it. Nothing else is left: the hooks resources are registered for teardown.

With a credential for the store (the store's `read` scope is enough to list, read and delete
a webhook), keep the token in an environment variable, never in a file you commit:

```bash
STORE='https://<store-api-host>/<api-version>'
DEPLOYMENT='<prefix>-<environment>'
CONNECTOR='<connector-id>'   # leave out the connector filter below to see every connector

# 1. Media Lake's webhooks for this deployment and connector, selected by their tags.
curl -s --max-time 30 -H "Authorization: Bearer $TOKEN" "$STORE/service/webhooks" \
  | jq -r --arg d "$DEPLOYMENT" --arg c "$CONNECTOR" '.[]
      | select(.tags["medialake.role"] == "connector-webhook"
               and .tags["medialake.deployment"] == $d
               and .tags["medialake.connector_id"] == $c)
      | [.id, .status, .url] | @tsv'
```

Follow the `Link: <…>; rel="next"` header if the store pages the list.

- A webhook whose tags were dropped by another client's tag-less `PUT` still has its `url`.
  Match the connector's endpoint URL instead: the connector read shows it while the connector
  exists; otherwise look for `url` values under the deployment's hooks base URL (`…/hooks/whk_…`).
- Before deleting, check the connector no longer exists, or is in **Check on a schedule** mode.
  Deleting the webhook of a live webhook-mode connector is undone by its next check, which
  registers it again.

```bash
# 2. Delete each one.
curl -s --max-time 30 -X DELETE -D - -H "Authorization: Bearer $TOKEN" "$STORE/service/webhooks/<webhook-id>"
```

Tear-down rehearsal: after deleting a test connector, the store's webhook list should match
what it was before the connector was created.

## Rotate a connector's key

The key is rotated automatically once it is 30 days old, by the first check after that. To
rotate now, open the connector's page and click **Rotate key** under **Store webhook**, or call
`POST /connectors/{id}/webhook/rotate` (`connectors:update`). The route answers `202`, or:

- `409 WEBHOOK_NOT_ACTIVE` when the connector has no working store webhook
  (`active`, `repairing` or `degraded`);
- `409 WEBHOOK_TRANSITION_IN_PROGRESS` while the webhook is being set up or turned off.

The worker then writes the new key and the old key's grace end in one secret version, so the
ingress always learns both together. At the first check at least 90 s later it `PUT`s the new
key to the store. The old key keeps working for `90 + 2 × reconcileIntervalMinutes × 60 + 1800`
seconds (about 42 minutes at the default 5-minute safety check), which the confirmation dialog
shows. A rotation is skipped, and logged `Rotation not started`, while another rotation or the
previous one's grace is still running. While the connector is paused the store is switched only
after resume.

Rotate after any suspected exposure of a key: the store account's delivery function logs its
input, which contains the key, so anyone who can read that log group can read the key. The
store owner should restrict that log group.

## What the states mean

The connector's page shows the store webhook's state; the API returns it in the connector read's
`webhook` block.

| Shown | State | Meaning | Action |
|---|---|---|---|
| Setting up | `activating` | the provisioning worker is creating the queues, the key, the endpoint and the store webhook. The connector checks the store on a schedule meanwhile | wait; it reads **failed** with `ACTIVATION_TIMED_OUT` after 10 minutes |
| Failed, with a reason and **Try again** | `activation_failed` | activation stopped and everything it created was rolled back. The connector keeps checking on a schedule. Reasons include `WEBHOOK_GATE_UNVERIFIED` (the endpoint did not refuse a request without the key), `WEBHOOK_REGISTRATION_MISMATCH`, `WORKER_UPDATE_TIMEOUT`, `QUEUE_RECENTLY_DELETED`, `WEBHOOK_KEY_NAME_IN_USE`, `WEBHOOK_KEY_UNAVAILABLE`, `DISPATCH_FAILED` | fix the cause the reason names (often the write integration's scopes: `read` and `write`, never `admin`), then **Try again** (`POST /connectors/{id}/webhook/activate`) |
| Active | `active` | the last check found the store webhook as expected | none |
| Repairing | `repairing` | the last check repaired it: re-registered a missing webhook, or `PUT` one in `error`, `disabled` while not paused, or with a changed field | none; frequent repairs show in `WebhookStatusRepairs{Kind}` |
| Not working | `degraded` | two checks in a row failed (the store unreachable, the write integration lost a scope, the key unreadable, or `WEBHOOK_WORKER_UNCONFIGURED`). New media is still found by the safety check, every `reconcileIntervalMinutes` | fix the cause; `WEBHOOK_WORKER_UNCONFIGURED` is repaired by switching to **Check on a schedule** and back |
| Turning off | `deactivating` | a switch to poll or a delete is removing the webhook and its resources | wait |

**The store's `error` status.** The store marks a webhook `error` when a delivery fails after
its retries, or at once on any `4xx`, and stops sending to it. An `error` webhook belonging to a
live connector is set back to `created` by that connector's next check, and the safety check's
reconciliation catches up the media missed meanwhile, within one `reconcileIntervalMinutes`.
An `error` webhook whose connector is gone is a leftover: delete it as above.
