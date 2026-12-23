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

## `gcs-notification.schema.json`

One message on a Google connector's hooks queue (a FIFO queue), sent by the webhooks ingress for a connector
endpoint with the `gcs_pubsub` profile after it verified Google's signed Pub/Sub push token.

| `kind` | Sent by | Means |
|---|---|---|
| `gcs.notification` | the webhooks ingress | Cloud Storage reported a change to one object; `hint` says the event, bucket, name and generation |

The endpoint accepts a push only if its `Authorization: Bearer` token is signed by Google (RS256, issuer
`https://accounts.google.com`, key set `https://www.googleapis.com/oauth2/v3/certs`), carries the endpoint's own
address as `aud`, and has `email` equal to the push service account and `email_verified` true. The audience and
sender are the endpoint record's `profileContext`; an endpoint missing either refuses every delivery (401).

Rules a producer must keep and a consumer may rely on:

- `tenantId` and `connectorId` come from the endpoint record, never from the request body.
- A hint is a reason to look at one object, never data: the worker re-reads Cloud Storage. Only `eventType`,
  `bucket`, `name`, `generation`, `overwrittenByGeneration`, `eventTime` and `messageId` are taken, from the push
  body's `message.attributes` and `message.messageId`. Each is untrusted text: `name` is at most 1,024 bytes with no
  control characters.
- No token, header, message data or raw body is ever on a message.
- The queue's message group is `{connectorId}:{n}` with `n` from 0 to 63 (the first byte of SHA-256 of `name`, modulo
  64), so one object's notices stay in order and different objects run apart.
- Deduplication is the queue's `MessageDeduplicationId`: `sha256(endpoint_id ‖ "gcs" ‖ messageId)`. Pub/Sub keeps
  the message id across redeliveries.
- Open content: consumers ignore fields they do not know.

## `azure-notification.schema.json`

One message on an Azure connector's hooks queue (a FIFO queue), sent by the webhooks ingress for a connector
endpoint with the `azure_event_grid` profile after it verified the connector's key.

| `kind` | Sent by | Means |
|---|---|---|
| `azure.notification` | the webhooks ingress | Blob Storage reported a change to one blob; `hint` says the event and the blob address |

The endpoint accepts a delivery only if header `x-medialake-key` carries the connector's key (the connector's own
key secret, with a grace period on rotation). The body must be a JSON array of exactly one event (more is 422).
Event Grid's `Microsoft.EventGrid.SubscriptionValidationEvent` is answered with `200 {"validationResponse": code}`
only after the key passed (a wrong key gets 401 even for a validation event), and nothing is queued for it.

Rules a producer must keep and a consumer may rely on:

- `tenantId` and `connectorId` come from the endpoint record, never from the request body.
- A hint is a reason to look at one blob, never data: the worker re-reads Blob Storage. Only `eventType`, `url`,
  `eTag`, `sequencer`, `eventTime`, `eventId`, `blobType` and `contentLength` are taken. Each is untrusted text or a
  number, bounded in length, with no control characters. `Microsoft.Storage.BlobCreated` and `BlobDeleted` are the
  only event types accepted.
- No key, header, topic, subject or raw body is ever on a message.
- The queue's message group is `{connectorId}:{n}` with `n` from 0 to 63 (SHA-256 of `url`).
- Deduplication is the queue's `MessageDeduplicationId`: `sha256(endpoint_id ‖ "azure" ‖ eventId)`.
- Open content: consumers ignore fields they do not know.

`fixtures/gcs-notification.{valid,invalid}.json` and `fixtures/azure-notification.{valid,invalid}.json` hold the
examples. `contracts/tests/test_object_store_notifications.py` checks them, and
`backend/tests/webhooks/test_contracts.py` drives each valid example through the real ingress.

## The connector endpoint record

A connector endpoint (created and changed only by the connectors service) carries its profile name
(`connector_profile` on the stored record) and `profileContext`: `{audience?, sender?}`, values the profile's policy is built from.
`profileContext` is accepted only on `POST /webhooks/connector-endpoints` and
`PATCH /webhooks/connector-endpoints/{id}` (as `profileContext`), holds no secret, and is returned by those routes
and the endpoint view. A profile with no secret (`gcs_pubsub`) takes no `secretArn`.
