# Apply Identity Decision

`identity-apply` · latest **1.0.0** · runs as `lambda`

> Turns a reviewer's identity decision into identity state.

Turns a reviewer's identity decision into identity state. The Review Service records WHAT was decided; this node makes it true, through the governed Entity Service routes and under the pipeline's own identity — which is why the Review Service holds only the narrow keep-distinct capability and cannot rename people. Consumes the typed IdentityDecision from identity-review's task-token callback and re-derives nothing: 'name' links to an existing identity or mints and names a new one at verificationState human_confirmed (unreachable from an unattended run), 'merge_into' calls the merge transition and points the cluster at the survivor, 'reject_not_person' creates no identity and writes no personId, and 'defer' is refused because a deferral sends no callback at all. Emits an identity-overlay artifact in exactly the shape face-resolve emits, so the same update-asset-metadata step writes the appearances lane whether a person or a policy named the identity. When the reviewer's naming decision confirms the celebrity vote's name on a mint and the vote carries the provider's stable id (from face-name), the id is bound as durable celebrity evidence on the new identity via POST /entities/{id}/evidence, authorized by the same review. A name that differs from the vote refutes it and binds nothing; a failure is logged and never fails the naming.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `decision` |  | The Step Functions callback payload from identity-review: {decision, status, decidedBy, notes, revisionCycle, purpose, identityDecision}. The typed identityDecision is the sole input — a payload this node cannot parse fails the run rather than being guessed at, because a guess would put a name onto content nobody chose. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `resolutions` |  | An identity-overlay artifact reference in the same shape face-resolve emits — one row per named cluster carrying {cluster_id, person_id, action, name_source, verification_state, review_id}. Wire it into update-asset-metadata (grain=segments, itemsSourceUri) to write the appearances lane. A 'not a person' decision emits an artifact with zero rows, so the lane gains no personId. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `reviewId` | Review | `text` | config |  |  | The review that authorizes every write. Normally taken from the callback; every governed call carries it as authorization.reviewId, which is how the routes tell a human decision from an unattended one. |
| `mapEmpty` | Review Fan-Out Iterated Nothing | `boolean` | config | `false` |  | Bind this to the review map's 'empty' output when the reviews are fanned out. It is NOT redundant with an empty manifest: when no cluster needed a reviewer — a landscape shot, an asset whose faces all appeared once, or review_mode off — 'map-items' short-circuits before writing a manifest and returns an EMPTY manifest URI. Without this flag that empty string would be indistinguishable from the single-decision wiring, and an asset in which nobody needed reviewing would fail for carrying no decision. With it set the node succeeds having applied nothing, and the appearances lane is still written with no personId, which is the true answer. |
| `mapManifestUri` | Review Fan-Out Manifest | `text` | config | `` |  | Set this to apply EVERY decision a fanned-out review produced, in one invocation. When the reviews are fanned out over candidates with 'map-items', each blocking iteration returns its own decision and the map's reduce manifest names them all; this node then folds them into a single identity-overlay artifact. Folding rather than a second Map is what the platform supports: map-items takes ONE processor, and a second Map cannot iterate the first one's results. Leave empty for the single-review path — wired directly to one identity-review, or as a chunk_size:1 map processor — which is unchanged. A chunk carrying no decision is SKIPPED, because a deferral is a real non-terminal outcome and failing the run would discard every other reviewer's answer. |
| `identityDecision` | Decision Override | `json` | config |  |  | An explicit typed decision, for a wiring that does not come straight off the callback. Normally omitted. |
| `clusterId` | Cluster | `text` | config |  |  | Explicit cluster id. Normally derived from the decision's candidateRef — it is what the appearances lane joins on. |
| `assetId` | Asset | `text` | config |  |  | Explicit asset id. Normally carried by the upstream output. |
| `cropKey` | Face Crop Key | `text` | config |  |  | A DERIVED-bucket key for the crop to enrol as this identity's face vector. Only used when faces.enrollment_enabled is on; omitted means the identity is named but stores no vector, which is a real documented state rather than a failure. An execution-prefix key must never be used — it expires with the run while the vector does not. |
| `cropFrameTimeMs` | Crop Frame Time (ms) | `number` | config |  |  | Offset of the crop within the source asset, recorded as the vector's provenance. |
| `cropBox` | Crop Bounding Box | `json` | config |  |  | Normalized bounding box of the crop, recorded as the vector's provenance. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Turns a reviewer's identity decision into identity state. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
