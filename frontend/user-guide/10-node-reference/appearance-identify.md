# Bind Identities To Lane Rows

`appearance-identify` · latest **1.0.0** · runs as `lambda`

> Puts the resolved personId onto lane rows, producing the artifact the lane is actually written from.

Puts the resolved personId onto lane rows, producing the artifact the lane is actually written from. Serves BOTH identity lanes: appearances.people rows carry clusterId (a face cluster) and audio.speaker-turns rows carry speaker (a provider label), and both are the same kind of thing — a run-local grouping key an overlay maps to a canonical identity — so joinKey selects which. face-name and the diarizer emit rows with no personId (a grouping key is never a canonical entity id, and writing one would break erasure and the rollups); face-suggest, face-resolve, identity-apply and speaker-identify each emit an identity-overlay saying which group became which person. This node is the join, and it is its own node because update-asset-metadata takes exactly one itemsSourceUri and because under map-items no single resolver invocation can see either the whole mapping or the lane rows — only a node downstream of the fan-out can fold the per-chunk overlays, by the same map-manifest route face-track uses. Overlays are merged by provenance rank, not arrival order: a human binding always beats collection_match, which beats transcript_inference, which beats machine_recurrence, so automation can never overwrite a reviewer's decision whatever order the artifacts are listed in. A group with no binding keeps no personId key at all — absent, not null.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `appearances` |  | face-name's appearance artifact — lane-ready segment rows keyed by clusterId, with no personId yet. |
| `overlays` |  | Where the cluster-to-person bindings come from. Either a map manifest (the fan-out case, via mapManifestUri or the upstream manifest_uri), a single overlay artifact from the upstream output, or an explicit overlayArtifacts list. An EMPTY set is legitimate and not an error: an asset whose faces all appeared once resolves nobody, and the right outcome is the lane written with no personId rather than a failed run. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `segments` |  | The joined artifact reference, for update-asset-metadata's itemsSourceUri with grain=segments and namespace appearances.people. Also reports row_count, identified_count and unidentified_count, which is the honest measure of how much of an asset's screen time is attributed. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `appearancesArtifact` | Appearance Rows | `json` | config |  |  | Explicit reference to face-name's appearance artifact. Normally wired rather than set. |
| `mapManifestUri` | Map Manifest | `text` | config |  |  | The map-items manifest whose per-chunk outputs carry the identity overlays. Required in the fanned-out (unattended) pipeline, because map-items keeps per-chunk outputs OUT of its own output — its concat reduce reads keys the resolvers do not emit, so the manifest is the only route to them. |
| `identityOverlay` | Identity Overlay | `json` | config |  |  | A single overlay artifact, for the un-fanned-out case — which is what the review-gated pipeline produces. |
| `overlayArtifacts` | Identity Overlays | `array` | config |  |  | An explicit list of overlay artifacts, for a graph that names them. Order does NOT decide precedence — provenance rank does. |
| `assetId` | Asset | `text` | config |  |  | Explicit asset id. Normally carried by the upstream output. |
| `joinKey` | Join Key | `select` | config | `clusterId` |  | The payload field holding the run-local grouping key: 'clusterId' for appearances.people (the default), 'speaker' for audio.speaker-turns. |
| `segmentsNamespace` | Lane | `select` | config | `appearances.people` |  | The lane these rows belong to, reported on the output so the downstream write does not have to repeat a string this node already knows. Default appearances.people. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Puts the resolved personId onto lane rows, producing the artifact the lane is |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
