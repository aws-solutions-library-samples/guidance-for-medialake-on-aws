# Prepare Voice Index Write

`voice-index-write` · latest **1.0.0** · runs as `lambda`

> Shapes labelled sentence voiceprints into the envelope Store Embeddings consumes, so they land in the speaker voiceprint index through the route layer.

Shapes labelled sentence voiceprints into the envelope Store Embeddings consumes, so they land in the speaker voiceprint index through the route layer. It SHAPES rather than writes: Store Embeddings owns vector writes and is the only node that knows the route layer exists, and the route indirection is what lets a physical index move without editing every producer. Adds three things neither upstream has — the join of voiceprints to speaker labels (BY ID; a positional join mis-attributes every vector after the first gap, and gaps are normal), the 'speaker' family tag that routes these to the voiceprint index rather than the audio CONTENT index, and the identity metadata. Does NOT invent a person_id: binding a voice to an identity is the entities domain's decision, and a provisional link written here would be indistinguishable from a confirmed one.

### Inputs

- `voiceprints` — any. Cluster Speakers' labelled rows, with the voiceprints arriving from Collect Voiceprints by reference.

### Outputs

- `output` — any. vectors in the inline shape Store Embeddings reads, each tagged speaker/clip and carrying tenant_id, asset_id and speaker_id. Plus the voiceprints that were skipped and why.

Runs as `lambda`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `voiceprints` |  | Cluster Speakers' labelled rows, with the voiceprints arriving from Collect Voiceprints by reference. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | vectors in the inline shape Store Embeddings reads, each tagged speaker/clip and carrying tenant_id, asset_id and speaker_id. Plus the voiceprints that were skipped and why. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset Id | `text` | wired | `` |  | The asset these voiceprints came from. Needed by both the vector key and any later cross-asset query. Falls back to asset_id in the upstream payload. |
| `representationId` | Representation Id | `text` | wired | `` |  | Optional representation id for the vector key. |
| `embeddingsPath` | Embeddings Path | `text` | wired | `embeddings` |  | Dot path to Collect Voiceprints' output. Each row needs id, embedding and times. |
| `embeddingsRef` | Embeddings Ref | `array` | wired |  |  | The voiceprints supplied directly, normally as a whole-value reference such as {{nodes.embed.output.embeddings}}. Needed when the voiceprints are not this node's primary upstream. |
| `labelsPath` | Labels Path | `text` | wired | `utterances` |  | Dot path to Cluster Speakers' labelled rows. Joined onto the voiceprints BY ID. |
| `labelsRef` | Labels Ref | `array` | wired |  |  | The speaker labels supplied directly, as a whole-value reference. The voiceprints and the labels come from two different upstreams, so at least one arrives this way. |
| `requireSpeakerLabel` | Require Speaker Label | `boolean` | wired | `true` |  | Skip a voiceprint with no speaker label instead of indexing it. An unlabelled vector is not wrong, it is unattributable: writing it puts a row in the index that no speaker_id query can find and that no later run can distinguish from a labelled one it failed to match. Turning this off is a deliberate choice to index anonymous voiceprints. |
| `embeddingsArtifact` | Embeddings Artifact | `json` | wired |  |  | The sentence voiceprints, as an artifact reference — normally {{nodes.<embed>.output.embeddings_artifact}}. Preferred over embeddingsRef and embeddingsPath for the size reason above. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Shapes labelled sentence voiceprints into the envelope Store Embeddings |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
