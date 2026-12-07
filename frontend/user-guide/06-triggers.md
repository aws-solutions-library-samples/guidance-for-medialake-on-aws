# Triggers

**You want to:** choose how a pipeline starts, and know what the trigger hands to
the first node.

Every pipeline has exactly one trigger. It is the leftmost node, it has no inputs,
and its single output — `trigger` — is what the first real node receives. The nine
trigger types, and when to reach for each:

| Trigger | Fires when | Reach for it when |
|---|---|---|
| [`manual-trigger`](10-node-reference/manual-trigger.md) | a person starts it — from the asset bin on selected assets, or from Test Pipeline | you want an on-demand tool, or you are building and testing |
| [`connector-ingest-trigger`](10-node-reference/connector-ingest-trigger.md) | a connector ingests a new asset (filter by connector, asset type, sub-type) | "every new video that arrives from X should…" — the default pipelines use this |
| [`connector-event-trigger`](10-node-reference/connector-event-trigger.md) | a connector reports a lifecycle event: a sync finished, failed, an object changed | you need to react to the connector itself, not to individual assets |
| [`representation-registered-trigger`](10-node-reference/representation-registered-trigger.md) | a representation of a selected purpose is registered on any asset, by anything | chaining on artifacts (chapter 7): "whenever a transcript exists, index it" |
| [`schedule-trigger`](10-node-reference/schedule-trigger.md) | a cron schedule elapses; can cap concurrent runs and add a fixed payload | nightly sweeps, periodic reports |
| [`pipeline-event-trigger`](10-node-reference/pipeline-event-trigger.md) | a specific pipeline starts, completes, or fails | chaining on lifecycle (chapter 7): "after that one finishes, run this" |
| [`service-event-trigger`](10-node-reference/service-event-trigger.md) | a platform service emits an event: asset updated, schema changed, pipeline completed | reacting to platform-level changes across many assets |
| [`agent-trigger`](10-node-reference/agent-trigger.md) | the interface agent launches it from chat, on the asset a user is looking at | you want a pipeline a user can invoke by asking |
| [`webhook-trigger`](10-node-reference/webhook-trigger.md) | an external system POSTs to the node's own URL and passes its authentication | Jira, a MAM, a build system — anything outside Media Lake that decides a run should start |

## What the trigger hands over

Every trigger's `trigger` output carries at least the **subject asset** when there
is one — `{{nodes.<alias>.output.asset_id}}` — and, for asset-bearing triggers, the
asset's storage location (`asset.bucket`, `asset.key`). Event triggers add the
event: which connector, which pipeline, which representation purpose. Each trigger's
reference page lists its output shape under **Outputs**.

Manual triggers can also carry a **payload**: a small JSON object you set in the
trigger's settings, or fields a person fills in the asset bin's launch form when the
pipeline declares a trigger form. That is how `{{nodes.manual_trigger.output.instructions}}`
in some shipped pipelines gets its value.

## Filtering

Triggers that fire on events accept filters in their settings so you only start on
what you mean:

- `connector-ingest-trigger`: which connector; which asset types and sub-types.
- `representation-registered-trigger`: which representation purposes (`proxy/web`, `text/transcript`, …).
- `pipeline-event-trigger`: which pipeline id; which event (`ExecutionStarted` / `ExecutionCompleted` / `ExecutionFailed`); whether to include the source run's output.
- `schedule-trigger`: the cron expression, and a concurrency limit.
- `webhook-trigger`: a Field Filter over the endpoint's mapped fields (`{"issueType": ["Bug"]}`).

A trigger without filters fires on everything of its kind. On a busy deployment that
is a lot of runs; narrow first.

## Webhooks

A `webhook-trigger` node gets **its own URL** — `https://hooks.<your-domain>/hooks/<id>`.
Open the node's settings, choose how the sender proves who it is (a Standard Webhooks,
GitHub or Jira signature, a custom HMAC, a bearer token, a signed JWT, an IP allowlist),
and copy the URL into the sending system. A generated secret is shown **once**.

- **Mapping** picks values out of the JSON body: a field `issueKey` mapped from
  `issue.key` arrives as `{{nodes.<alias>.output.params.issueKey}}`. A *subject* mapping
  yields the run's asset; a *location* mapping yields `params.source_location`.
- **Test a request** in the settings runs the authentication and mapping on a sample and
  shows the trigger output — nothing is published.
- The sender gets `202` with a `deliveryId` and the `executionId` of the run it starts.
  Retrying with the same `Idempotency-Key` returns the same ids and starts nothing twice.
- The URL is **inactive until the pipeline is deployed** with the node, answers `503`
  while the pipeline is disabled, and stops existing when the node is removed.
- **Recent deliveries** shows every request, refusal (in plain words, with the code
  beside it) and the run each one started — the run id opens the run; an accepted
  delivery can be replayed, and the replay appears as its own row.
- Authentication methods the tenant policy does not allow are shown greyed out with
  the reason, so you learn before saving rather than after.

Settings → Webhooks lists every endpoint and holds the tenant's webhook policy. Job
callbacks expire with their job and are shown as **Expired** (hidden by default; a switch
reveals them). To call *out* to a system, use
[`send-webhook`](10-node-reference/send-webhook.md).

## One trigger, or several pipelines?

If you want the same work to happen on ingest *and* on demand, make two small
pipelines that call a shared third one (chapter 7, sub-workflows) rather than trying
to give one pipeline two triggers — a pipeline has exactly one.

## When it goes wrong

- **The pipeline never starts.** Is it `deployed` (not `draft`/`paused`)? Do the filters match what actually happened? For `pipeline-event-trigger`, is the pipeline id still the current one (re-imported pipelines get new ids)?
- **It starts far too often.** Filters are empty, or a `representation-registered-trigger` is matching a purpose that many pipelines produce. Narrow it; pause the pipeline meanwhile.
- **The first node fails with `VAR_001` on `asset_id`.** The trigger that fired carries no asset (a schedule, a connector lifecycle event). Use a trigger that does, or a node that does not need one.
- **A webhook sender gets `401`.** The signature or token does not match — run the request through **Test a request** to see which check failed. `404` means the URL is wrong or the endpoint was removed; `503`, that the pipeline is not deployed or is disabled.
- **`agent-trigger` pipelines do not appear in chat.** The pipeline must be deployed, and the agent only offers it for asset types its trigger accepts.

Next: [Connecting pipelines together](07-connecting-pipelines.md).
