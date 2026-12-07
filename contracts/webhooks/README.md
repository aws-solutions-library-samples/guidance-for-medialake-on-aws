# Webhook contracts

## `signature-vectors.json`

Signature test vectors for the webhooks ingress verifiers.

## `connector-notification.schema.json`

One message on a connector's hooks queue: the SQS FIFO queue (group = the connector id) that
webhook-triggered ingest for live TAMS sources reads. Design:
the design notes.

| `kind` | Sent by | Means |
|---|---|---|
| `tams.notification` | the webhooks ingress, after it verified the store's key on a connector endpoint | the store reported a change; `hint` says which Flow or Source |
| `sweep` | the connector's worker (the tick, and its `observe` action in webhook mode) | reconcile one watched source (`sourceRef`) |
| `check` | the worker's tick | check and repair the store webhook |
| `rotate` | the worker, from the on-demand rotate route | start a key rotation |
| `pause`, `resume` | the worker, from the connector's pause and resume | disable or re-enable the store webhook |

Rules a producer must keep and a consumer may rely on:

- `tenantId` and `connectorId` come from the endpoint record, never from the request body. The
  worker still acknowledges, and counts as `unmatched`, a message that names another tenant or
  connector.
- A hint is a reason to observe a source, never data: the worker re-reads the store.
- No key, header, URL or raw body is ever on a message.
- Deduplication is the queue's `MessageDeduplicationId`, not a message field: for
  `flows/segments_deleted`, `sha256(endpoint_id ‖ "segments_deleted" ‖ flow_id ‖ floor(receivedAt / 10 s))`;
  for every other notification, `sha256(endpoint_id ‖ raw body)`; for the worker's own messages a
  64-character SHA-256 hex digest of the kind, the source ref where there is one, and the tick
  minute or request id.
- Open content: consumers ignore fields they do not know.

`fixtures/connector-notification.valid.json` holds one example of each kind and of each
subscribed store event; `fixtures/connector-notification.invalid.json` holds messages the
contract refuses, each with the rule it breaks. `contracts/tests/test_connector_notification.py`
checks both.
