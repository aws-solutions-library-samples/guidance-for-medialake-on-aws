# Wait for Callback

Sends a single-use callback URL to an HTTPS endpoint, then pauses the run until something POSTs to that URL. Resumes with the posted output; when the wait times out, fails the step or follows **Timed Out**.

## What is sent

```json
{"type": "medialake.callback.requested", "timestamp": "<ISO 8601>",
 "data": {"callback": {"url": "<single-use URL>", "method": "POST", "expires_at": "<ISO 8601>",
                       "body": {"status": "completed", "output": {}}},
          "execution_id": "…", "pipeline_id": "…", "step": "…", "payload": <Payload or upstream data>}}
```

with `webhook-id`, `webhook-timestamp`, `Idempotency-Key` (same as `webhook-id`) and, when
a Signing Secret is bound, a Standard Webhooks `webhook-signature`.

## Resuming the run

POST to the callback URL:

- `{"status": "completed", "output": {...}}` resumes the run. `output` reaches the next
  step as `external_result`, after boundary validation.
- `{"status": "failed", "error": "why"}` fails the step.

The URL works once, and only until the wait's timeout (at most seven days).

## Gotchas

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
