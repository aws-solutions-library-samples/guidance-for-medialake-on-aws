# Webhook Trigger

Starts the pipeline when an external system calls this node's own webhook URL. Each node gets a unique endpoint with its own authentication.

## When to use it

Use it when something outside Media Lake decides a run should start — a Jira automation,
a MAM, a build system, a customer's own service. The caller needs no Media Lake account:
it posts to `https://hooks.<your-domain>/hooks/<endpointId>` and proves itself with the
authentication configured on the endpoint (HMAC signature, Standard Webhooks, JWT,
bearer token, IP allowlist, or a preset such as Jira or GitHub).

## How it works

- **One endpoint per node.** Adding the node to a pipeline creates its endpoint; the URL
  exists before the first deploy so the sender can be set up early. Removing the node
  revokes it. Cloning a pipeline creates new endpoints; exports never contain them.
- **Authentication and field mapping live on the endpoint**, not in the pipeline
  version. Changing either takes effect immediately and is audited; no redeploy.
- **The caller gets an id back.** A `202` response carries `deliveryId` and
  `executionId` — the id of the run the request starts, so the caller can correlate.
  Retrying with the same `Idempotency-Key` returns the same ids and starts nothing twice.
- **A paused pipeline answers `503`** with `Retry-After`, so a retrying sender delivers
  once the pipeline is enabled again.

## Gotchas

- A webhook run may have **no subject asset** — a parameters-only run is allowed. If the
  first node requires an asset, map one with the endpoint's subject mapping.
- A media URL in the request is **not** a subject. Map it to `params.source_location` and
  feed it to an import node.
- `Field Filter` matches the **mapped** fields, not the raw body.
