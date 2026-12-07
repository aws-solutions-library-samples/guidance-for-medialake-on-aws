# Identify Speakers

`speaker-identify` · latest **1.0.0** · runs as `lambda`

> Binds identities to diarized speakers using names lifted from the transcript.

Binds identities to diarized speakers using names lifted from the transcript. Evidence-based, never biometric: no voiceprint is computed, stored or compared, so there is no collection and no similarity score — which is why the rules are deliberately stricter than the face path's. A name resolves only if its extractor confidence clears 0.9, its excerpt is present and quotable, its speaker label matches the turn being named, and the speaker holds at least three turns; cross-speaker attribution may reach a reviewer and may never resolve unattended, because binding a third-person name to the right label is the part this phase cannot measure. Consumes the audio.speaker-turns lane whoever wrote it (today ext-diarization-ver2), so when diarization goes native no identity code changes. Resolution matches by NAME against the tenant's existing identities and mints only when nobody matches, at verificationState machine_named under its own policy ref so an auditor can isolate every identity named this way. Emits an identity-overlay in the same shape the face path emits, so appearance-identify writes the lane with no second implementation of the join.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `speaker_turns` |  | The diarized turns from the audio.speaker-turns lane, as an artifact reference (bulk) or an inline list (a short interview). An EMPTY turn set is not an error: an asset with no speech legitimately has no speakers. |
| `transcript_evidence` |  | The transcript_evidence blocks a name-extraction prompt produced over the audio.transcript lane — {inferred_name, pattern, excerpt, excerpt_time_ms, speaker_label, confidence, extractor}. Extraction is a prompt on the existing Models Service text path, not a new model and not a node release, so a prompt change is a configuration change. A block naming a label the diarizer never produced is dropped. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `candidates` |  | One row per speaker label with its turn count, speaking time, route (evidence \| review \| accept), the transcript evidence and any validation problems. Evidence is retained whatever the route — below the floor, defective or cross-speaker, it is still what a reviewer or an audit reads. |
| `resolutions` |  | The accepted bindings, keyed by speaker label under the overlay contract's cluster_id so one join node serves both lanes. Wire it into appearance-identify with joinKey=speaker to write audio.speaker-turns. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `speakerTurnsArtifact` | Speaker Turns | `json` | config |  |  | Artifact reference to the diarized turns. Normally wired rather than set. |
| `transcriptEvidence` | Extracted Names | `array` | config |  |  | The extraction prompt's output. Normally wired. |
| `reviewMode` | Review Mode | `select` | config |  |  | The pipeline's review policy. 'required' routes every name to a reviewer and resolves nothing; 'confidence' and 'off' both additionally require the deployment's faces.unattended_identities flag, because naming a person without a human is naming a person without a human whichever modality produced the claim. |
| `transcriptNameMinConfidence` | Name Confidence Floor | `number` | config | `0.9` |  | Extractor confidence at or above which a name may resolve (default 0.9). Below it the block is evidence and names nobody in ANY mode, attended included — an under-confident extraction should not reach a reviewer as a proposal, because a reviewer shown a name tends to confirm it. Raising it is safe; lowering it is the knob that would let unmeasured extraction quality name people. |
| `assetId` | Asset | `text` | config |  |  | Explicit asset id. Normally carried by the upstream output. |
| `speakerTurns` | Speaker Turns | `array` | wired |  |  | Inline diarized turns, for a short asset. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Binds identities to diarized speakers using names lifted from the transcript. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
