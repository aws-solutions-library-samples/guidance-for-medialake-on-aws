# Webhook contracts

## `signature-vectors.json`

Signature test vectors for the webhooks ingress verifiers. The `box` entries (body, `BOX-DELIVERY-TIMESTAMP`,
both keys, both base64 digests) were computed with `openssl dgst -sha256 -hmac` over the body bytes followed by
the timestamp bytes, as Box's signature guide describes.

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

## `box-notification.schema.json`

One message on a Box connector's hooks queue (a FIFO queue, group = the connector id), sent by the webhooks
ingress for a connector endpoint with the `box` profile after it verified Box's HMAC signature.

| `kind` | Sent by | Means |
|---|---|---|
| `box.notification` | the webhooks ingress | Box reported a change; `hint` says the trigger and the file or folder |

Rules a producer must keep and a consumer may rely on:

- `tenantId` and `connectorId` come from the endpoint record, never from the request body.
- A hint is a reason to observe a folder, never data: the worker re-reads Box. Only `trigger`, `eventId`
  (Box's event id), `createdAt`, `sourceType`, `sourceId` and `webhookId` are taken from the body.
  `sourceType` and `sourceId` are always set for `FILE.*` and `FOLDER.*` triggers and may be null for
  `WEBHOOK.DELETED` and `NO_ACTIVE_SESSION`. Ids are digit strings.
- No key, signature, header, URL, file name, path, user or raw body is ever on a message.
- Deduplication is the queue's `MessageDeduplicationId`: `sha256(endpoint_id ‖ "box" ‖ eventId)`. Box keeps the
  event id across its retries, so a retry collapses.
- Open content: consumers ignore fields they do not know.
- The Box worker's own kinds (sweep, check, and the like) are not defined here yet.

`fixtures/box-notification.valid.json` holds one example of each trigger; `fixtures/box-notification.invalid.json`
holds messages the contract refuses, each with the rule it breaks. `contracts/tests/test_box_notification.py`
checks both, and `backend/tests/webhooks/test_contracts.py` drives each valid example through the real ingress.
