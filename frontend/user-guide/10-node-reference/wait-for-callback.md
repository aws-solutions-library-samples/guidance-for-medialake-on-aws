# Wait for Callback

`wait-for-callback` · latest **1.0.0** · runs as `task_token`

> Sends a single-use callback URL to an HTTPS endpoint, then pauses the run until something POSTs to that URL. Resumes with the posted output, or routes to Timed Out when no callback arrives in time.

Sends a single-use callback URL to an HTTPS endpoint, then pauses the run until something POSTs to that URL. Resumes with the posted output; when the wait times out, fails the step or follows **Timed Out**.

### What is sent

```json
{"type": "medialake.callback.requested", "timestamp": "<ISO 8601>",
 "data": {"callback": {"url": "<single-use URL>", "method": "POST", "expires_at": "<ISO 8601>",
                       "body": {"status": "completed", "output": {}}},
          "execution_id": "…", "pipeline_id": "…", "step": "…", "payload": <Payload or upstream data>}}
```

with `webhook-id`, `webhook-timestamp`, `Idempotency-Key` (same as `webhook-id`) and, when
a Signing Secret is bound, a Standard Webhooks `webhook-signature`.

### Resuming the run

POST to the callback URL:

- `{"status": "completed", "output": {...}}` resumes the run. `output` reaches the next
  step as `external_result`, after boundary validation.
- `{"status": "failed", "error": "why"}` fails the step.

The URL works once, and only until the wait's timeout (at most seven days).

### Gotchas

- **The callback URL is a bearer credential.** Anyone holding it can resume the run.
  It is never written to the step's output, logs or recorded calls; keep it as secret at
  the receiver.
- The URL is registered before it is sent, so a fast callback is never lost.
- Delivery is tried three times in the same invocation (transport errors, 429, 5xx),
  with the same `webhook-id` and URL. A 4xx, a refused address, or three failures
  cancel the wait, so the URL stops working, and the step fails.
- The step is never retried by Step Functions: a retry would get a new task token, and
  the URL already sent would resume nothing. A redrive registers and sends a new URL.
- Connect **Timed Out** and a wait that runs out routes there instead of failing
  (`timed_out`, `timeout_seconds`, `error`, `cause`), and only a callback runs the steps on
  **Result**. Left unconnected, a timeout fails the step.
- **Result** also carries `terminal_event_ref` (where the completion was recorded) and
  `submitted_request_ref` / `output_paths`, which are empty for a callback.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Upstream data. Sent as the delivery's payload when Payload is empty. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | What the callback posted, after the run resumed. When Timed Out is connected, only a callback runs the steps here. |
| `timed_out` |  | Runs when no callback arrived within Timeout, instead of failing the step. Leave it unconnected and a timeout fails the step. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `url` | Delivery URL | `text` | config |  |  | HTTPS endpoint that receives the callback URL. Private, loopback and link-local addresses are refused. |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `86400` |  | How long to wait for the callback. Then the run goes to Timed Out if it is connected, otherwise the step fails. 300 to 604800 (seven days, the longest a callback URL lives). |
| `event_type` | Event Type | `text` | config | `medialake.callback.requested` |  | The 'type' field of the delivery. |
| `payload` | Payload | `json` | either | `{}` |  | Data sent with the callback URL, for the receiver to act on. Leave empty to send the upstream data. Supports {{...}} references. |
| `signing` | Signing Secret | `integration_reference` | config |  |  | Optional secure value holding a Standard Webhooks secret (whsec_…). When set, the delivery carries webhook-signature so the receiver can verify it came from this pipeline. The secret itself is never sent. |
| `headers` | Extra Headers | `keyvalue` | config | `{}` |  | Additional delivery headers. The webhook-* and Content-Type headers are set by the node. Do not paste API keys here: a request carrying a stored secret is refused. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Sends a single-use callback URL to an HTTPS endpoint, then pauses the run |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
