# Send Webhook

`send-webhook` · latest **1.0.0** · runs as `lambda`

Posts a JSON event to an HTTPS URL, optionally signed.

> POSTs a JSON event to an external HTTPS URL, optionally signed with a Standard Webhooks signature. Retries reuse the same webhook-id so the receiver can deduplicate.

POSTs a JSON event to an external HTTPS URL, optionally signed with a Standard Webhooks signature. Retries reuse the same webhook-id so the receiver can deduplicate.

### What is sent

```json
{"type": "<Event Type>", "timestamp": "<ISO 8601>", "data": <Payload or upstream data>}
```

with headers `webhook-id`, `webhook-timestamp`, `Idempotency-Key` (same as `webhook-id`)
and, when a Signing Secret is bound, `webhook-signature: v1,<base64>` — the
[Standard Webhooks](https://www.standardwebhooks.com/) scheme, so any Standard Webhooks
library verifies it. Media Lake's own inbound webhooks verify it too.

### Gotchas

- The signing secret must be a Standard Webhooks secret (`whsec_` + base64). Store it as
  a **secure value** integration; bind it in Signing Secret.
- `webhook-id` is derived from the execution and node, so a retried step sends the same
  id: deduplicate on it at the receiver.
- Only public HTTPS addresses are reachable; redirects are re-checked on every hop.
- 429 and 5xx are retried (step retries); a 4xx fails the step, or routes to Rejected
  when Fail on Error is off.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Sent as the event's data when Payload is empty. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `delivered` |  | The receiver answered 2xx. |
| `rejected` |  | The receiver refused the event (4xx) and Fail on Error is off. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `url` | URL | `text` | config |  | The HTTPS endpoint to post to. Private and loopback addresses are refused. | HTTPS endpoint to POST to. Private, loopback and link-local addresses are refused. |
| `event_type` | Event type | `text` | config | `medialake.pipeline.event` | The event's `type` field, for example `medialake.asset.processed`. | The 'type' field of the sent event, e.g. medialake.asset.processed. |
| `payload` | Payload | `json` | either | `{}` | The event's data. Empty: the upstream data is sent. | The event's data. Leave empty to send the upstream data. Supports {{...}} references. |
| `signing` | Signing secret | `integration_reference` | config |  | A secure value holding a Standard Webhooks secret. Set, every request is signed. | Optional secure value holding a Standard Webhooks secret (whsec_…). When set, every request carries webhook-signature. The secret itself is never sent. |
| `headers` | Extra headers | `keyvalue` | config | `{}` | Extra request headers. The `webhook-*` and Content-Type headers cannot be set. | Additional request headers. The webhook-* and Content-Type headers are set by the node and cannot be overridden. |
| `fail_on_error` | Fail on error | `boolean` | config | `true` | Whether a 4xx answer fails the step or goes to Rejected. | Fail the step when the receiver answers 4xx. When off, a 4xx routes to the Rejected output instead. 429 and 5xx are always retried. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. POSTs a JSON event to an external HTTPS URL, optionally signed with a |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
