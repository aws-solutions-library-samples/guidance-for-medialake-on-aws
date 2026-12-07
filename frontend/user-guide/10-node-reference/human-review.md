# Human Review

`human-review` · latest **1.0.0** · runs as `human_approval`

> Pauses the pipeline for a human review gate.

Pauses the pipeline for a human review gate. Creates a review in the Review Service via POST /reviews carrying the workflow execution id, pipeline id, and the Step Functions task token; the Review Service persists the token and resumes the workflow on decision or timeout. With 'waitForCompletion' true (the default) the workflow pauses on the .waitForTaskToken state until the reviewer decides — on decision the Review Service calls SendTaskSuccess with {decision, decidedBy, notes, revisionCycle} (plus subjectDecisions[] — one {subjectKey, ref, decision} per asset-segment subject — for segmented reviews) and the downstream choice states route on the aggregate 'decision' verb (approve / reject / changes / timeout, plus partially_approved for segmented reviews — partially_approved defaults to the reject path when unmapped). With 'waitForCompletion' false the review is created and the workflow continues immediately. Tenant identity rides the signed request header only, never the body. This node never imports Review Service code — it speaks only the POST /reviews HTTP contract.

A review goes to a queue: Queue (`queueId`) names one, and empty uses the review type's default queue, then General. Assignees are optional; with nobody named the review waits in its queue until a member claims it. Teams take queue work by being members of the queue.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry asset_id (via detail.asset_id or asset_id) used to build the review when 'assets' is not set explicitly. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `approved` |  | Runs when the reviewer approves. Needs Wait for Completion on. |
| `rejected` |  | Runs when the reviewer rejects. Also taken by a partially approved segmented review when that has no route of its own. Needs Wait for Completion on. |
| `changes_requested` |  | Runs when the reviewer requests changes. Needs Wait for Completion on. |
| `timed_out` |  | Runs when the review times out with no decision (timeoutAction auto_approve/auto_reject resolve to Approved/Rejected instead). Needs Wait for Completion on. |
| `review_created` |  | Only with Wait for Completion off: runs as soon as the review is created, carrying {review_id}, without waiting for a decision. Refused at deploy while Wait for Completion is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `reviewType` | Review Type | `text` | config |  |  | The Review Service review type id (typeId). Constrains allowed decisions and default SLA/priority server-side. |
| `queueId` | Queue | `select` | config |  |  | Queue the review goes to. Pick it by name; the review stores its queue id. Empty: the review type's default queue, then General. With no assignees the review waits there for a member to claim it. |
| `assignees` | Assignees | `multiselect` | config | `[]` |  | Optional users to assign the review to. Pick them by name; the review stores their user ids. Empty: the review waits in its queue for a member to claim. |
| `priority` | Priority | `select` | config |  |  | Review priority (e.g. low, normal, high, urgent). Defaults to the review type's default priority. |
| `instructions` | Instructions | `text` | config |  |  | Free-text guidance surfaced to the reviewer. |
| `timeoutHours` | Timeout (hours) | `number` | config |  |  | Hours until the primary review timeout fires. Used to derive dueAt when an explicit dueAt is not supplied; the Review Service schedules the timeout and SLA-breach checks from it. |
| `timeoutAction` | Timeout Action | `select` | config |  |  | Action applied when the primary timeout fires: auto_approve, auto_reject, or fail (fails the workflow step). Phase 1 values. |
| `waitForCompletion` | Wait for Completion | `boolean` | config | `true` |  | When true (default), the run pauses until the review is decided or times out and continues through Approved, Rejected, Changes requested or Timed out. A decision with no wired output ends the run successfully at the review. When false, the review is created and the run continues at once through Review created. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Pauses the pipeline for a human review gate. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
