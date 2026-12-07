# Face Resolve

`face-resolve` · latest **1.0.0** · runs as `lambda`

> The synchronous identity write path: match before minting, mint, classify, attach faces — one governed route call per step, chunked.

The synchronous identity write path: match before minting, mint, classify, attach faces — one governed route call per step, chunked. It performs no writes of its own; every durable thing it creates is created by calling the route that owns it, because a pipeline node cannot write a row. MATCH BEFORE MINTING is the first step and the important one: a match the policy accepted reuses the existing identity and mints nothing, which is what keeps one person from becoming one identity per asset. Only a RECURRING cluster mints — a face seen once is not an identity, and minting on one appearance is how a library accumulates tens of thousands of unlinked drafts. A mint creates an unknown_recurring_identity, draft until named and excluded from default browse and search while it is; lifecycleState and verificationState are service-derived and cannot be asserted from the body. Classification carries policyRef plus run id as the authorizing evidence and tops out at machine_named — human_confirmed is unreachable without a human, enforced by the transition route. Face attachment goes through POST /entities/{id}/faces, whose route holds the deployment's only IndexFaces grant on a tenant collection; it is SKIPPED, not refused, when faces.enrollment_enabled is off, so the identity still exists and is still named but has no stored vector. EVERY write is idempotent, because a synchronous chain that dies half-finished is the normal case rather than the exception: the mint key is derived from the candidate record's own identity (tenant, asset, run, cluster), which is stable across retries because cluster ids are stable within a run; the transitions are natural no-ops when re-applied; face attachment is keyed to the Rekognition face id; and this node records its per-cluster progress so a retry re-reads what already resolved. It refuses to run at all in a review-gated deployment or a review_mode=required pipeline — failing loudly beats the same bug's other shape, a node that quietly resolves nothing and looks like it worked.

### Versions

1.2.0 (person-faces D-4): every `POST /entities/faces/resolve` carries `coResolvedEntityIds`,
the other clusters' top matches in the run, so the route honours only the keep-distinct
decisions involving someone else in the run. A 409 `FACES_OFF` or `FACES_NOT_PERSISTENT` from
the resolve or attach route ends the chunk with `skipped: faces_not_persistent`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `candidates` |  | face-suggest's output — the candidate artifact reference plus the asset id and review mode. Under map-items each chunk additionally names the cluster ids it is responsible for, which fixes the per-invocation budget regardless of how crowded the asset is and makes the chunk boundary the retry boundary. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `resolutions` |  | resolutions is the reference to this chunk's identity-overlay artifact — one row per resolved cluster carrying its personId, whether the identity was minted or reused, the match evidence, the stored face id (empty when enrollment is off), the policyRef and the run id. resolved_count, minted_count, reused_count, attached_count and skipped_count report the outcome; the artifact doubles as the progress record a retry reads. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Falls back to the asset id on face-suggest's output. |
| `reviewMode` | Review Mode | `select` | config | `confidence` |  | Must match the pipeline's review policy. 'required' is deliberately not an option here: it means every resolution is a review, so this node would have nothing to do, and a pipeline that deploys it anyway is misconfigured. Both permitted values additionally require the deployment's faces.unattended_identities flag, which is checked at pipeline deploy AND again here — and independently refused by the transition routes. |
| `identityKind` | Identity Kind | `text` | config | `unknown_recurring_identity` |  | The kind an unattended resolution classifies the identity as. Defaults to unknown_recurring_identity — a recurring face with no name yet, which is what a pipeline is entitled to assert. Naming it a human_person is a claim only a human or a collection match can support. |
| `identityAutoAccept` | Identity Auto-Accept | `number` | config | `99` |  | Similarity at which the pre-mint re-check reuses an existing identity instead of minting. Keep it equal to face-suggest's identityAutoAccept; floored at 95. |
| `faceIndex` | Face Index (for new enrollments) | `text` | config | `` |  | Slug of the CUSTOM face index an identity's FIRST stored face is enrolled into (tenant-face-indexes): a newly minted identity, or a matched one that has no stored face yet. Empty (default) lets the Entity Service decide: the entity type's routing, then the tenant default. An identity that already has a home index keeps it — no request can move it. The route validates the slug (must exist, be active and searchable) and FAILS the attachment rather than falling back, so a mistyped slug is loud, not a silent enrollment into the default. |
| `clusterIds` | Cluster IDs | `text` | config |  |  | Comma-separated cluster ids this invocation is responsible for. Normally supplied per chunk by map-items. Empty means all clusters, which is the single-invocation case. |
| `candidatesArtifact` | Candidates Artifact | `json` | config |  |  | Explicit candidate-artifact reference. |
| `progressArtifact` | Progress Artifact | `json` | config |  |  | A previous attempt's resolutions artifact. Optional: without it the routes still converge, because every write is idempotent — but the retry pays for the work again, and on a crowded asset that is what pushes a chunk past its own timeout. |
| `cropKey` | Crop Key Override | `text` | config |  |  | Explicit derived-bucket key for the crop to index. Normally taken from the candidate's published best frames. A crop that has not been published somewhere durable is skipped rather than indexed from the execution prefix, because a vector must outlive its source image. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. The synchronous identity write path: match before minting, mint, classify, |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
