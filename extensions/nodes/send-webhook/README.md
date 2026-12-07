# Send Webhook

POSTs a JSON event to an external HTTPS URL, optionally signed with a Standard Webhooks signature. Retries reuse the same webhook-id so the receiver can deduplicate.

## What is sent

```json
{"type": "<Event Type>", "timestamp": "<ISO 8601>", "data": <Payload or upstream data>}
```

with headers `webhook-id`, `webhook-timestamp`, `Idempotency-Key` (same as `webhook-id`)
and, when a Signing Secret is bound, `webhook-signature: v1,<base64>` — the
[Standard Webhooks](https://www.standardwebhooks.com/) scheme, so any Standard Webhooks
library verifies it. Media Lake's own inbound webhooks verify it too.

## Gotchas

- The signing secret must be a Standard Webhooks secret (`whsec_` + base64). Store it as
  a **secure value** integration; bind it in Signing Secret.
- `webhook-id` is derived from the execution and node, so a retried step sends the same
  id: deduplicate on it at the receiver.
- Only public HTTPS addresses are reachable; redirects are re-checked on every hop.
- 429 and 5xx are retried (step retries); a 4xx fails the step, or routes to Rejected
  when Fail on Error is off.
