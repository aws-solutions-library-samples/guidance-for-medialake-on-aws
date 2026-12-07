# Identity Review

`identity-review` · latest **1.0.0** · runs as `human_approval`

> Opens a TYPED identity.naming review for one candidate face cluster and pauses the workflow on its task token.

Opens a TYPED identity.naming review for one candidate face cluster and pauses the workflow on its task token. Distinct from human-review, which is a generic gate and cannot express an IdentityNamingPayload: this node copies the cluster's quality-ranked evidence frames, its celebrity vote and its ranked collection matches into the review at creation time, so the review survives the run's artifacts expiring. One cluster per invocation, because a review asks a person about one identity and the .waitForTaskToken integration hands out one task token per invocation — wire it under map-items over face-suggest's review_chunks with chunk_size 1. The decision that comes back on the token is applied by identity-apply, never by this node. Tenant identity rides the signed request header only, never the body.

The review type defaults to `identity`, whose reviews wait unassigned in the Identity queue until a member claims one. Queue (`queueId`) sends them elsewhere and assignees are optional; teams work through queue membership.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `candidate` |  | One review descriptor from face-suggest's review_chunks plan: {chunk_index, asset_id, cluster_id, candidates}. Under map-items this arrives wrapped as {items: [descriptor]} and is unwrapped; a chunk carrying more than one descriptor is refused, because this invocation holds exactly one task token. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `decision` |  | With waitForCompletion=true the workflow resumes on the Review Service's SendTaskSuccess, whose payload carries {decision, status, decidedBy, notes, revisionCycle, purpose, identityDecision} — the full typed IdentityDecision, which identity-apply consumes without re-deriving anything. With waitForCompletion=false, carries the created {review_id} and the workflow continues. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `reviewType` | Review Type | `text` | config | `identity` |  | The Review Service review type id (typeId). Default identity, the built-in naming type, whose reviews wait in the Identity queue. It constrains the allowed decisions and the default SLA and priority server-side. |
| `candidatesArtifact` | Candidates Artifact | `json` | config |  |  | Explicit candidate artifact reference. Normally omitted — each review_chunks descriptor already names the artifact it came from. |
| `clusterId` | Cluster | `text` | config |  |  | Explicit cluster id, for a single-invocation wiring without map-items. Normally omitted. |
| `assetId` | Asset | `text` | config |  |  | Explicit asset id. Normally omitted — the descriptor carries it. |
| `reviewMode` | Review Mode | `select` | config |  |  | The pipeline's review policy, passed through so this node can refuse to run in a deployment where reviews are switched off. 'off' is a hard error: opening reviews nobody intended is the failure this catches. |
| `queueId` | Queue | `select` | config |  |  | Queue the review goes to. Pick it by name; the review stores its queue id. Empty: the review type's default queue (Identity for the identity type), then General. With no assignees the review waits there for a member to claim it. |
| `assignees` | Assignees | `array` | config |  |  | Optional user ids to assign the review to. Empty: the review waits in its queue for a member to claim, which is usually right for identity triage. |
| `priority` | Priority | `select` | config |  |  | Review priority. Defaults to the review type's default. |
| `instructions` | Instructions | `text` | config |  |  | Free-text guidance surfaced to the reviewer. |
| `timeoutHours` | Timeout (hours) | `number` | config |  |  | Hours until the primary review timeout fires; used to derive dueAt when an explicit one is not supplied. |
| `timeoutAction` | Timeout Action | `select` | config |  |  | Action applied when the primary timeout fires: auto_approve, auto_reject, or fail. For identity work 'fail' is usually right — auto-approving an unanswered 'who is this?' would name somebody nobody looked at. |
| `waitForCompletion` | Wait for Completion | `boolean` | config | `true` |  | When true (default) the workflow pauses until the review is decided. When false the review is created and the workflow continues — which means nothing applies the decision, so only use it for a queue-filling pass. |
| `maxOccurrences` | Max Evidence Frames | `number` | config | `24` |  | How many quality-ranked evidence frames to copy into the review (default 24, the Review Service's own cap). The payload has to fit a DynamoDB item, and the trim takes the low-quality tail rather than the frames the ranking exists to surface. |
| `title` | Title | `text` | config |  |  | Review title. Defaults to 'Who is this? (asset / cluster)'. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Opens a TYPED identity.naming review for one candidate face cluster and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
