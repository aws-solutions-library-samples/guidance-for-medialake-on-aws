# Export Segment Transcript

`export-segment-transcript` · latest **1.0.0** · runs as `lambda`

> Writes an asset's transcript segment lane as the rich JSON transcript (sentences with start, end, speaker_id, text and confidence) that Load Output reads, and outputs its s3:// uri.

Reads an asset's transcript segment lane (`audio.transcript` by default, paged through the
asset service) and writes it as the rich JSON transcript the VoD transcript consumers read:
the document `build-diarization-output` registers as `text/transcript` and `load-output`
parses with `segmentsPath: sentences`. The document goes to this node's execution prefix
(`artifacts/transcript.json`) and the node outputs its `uri`; it registers no
representation.

```json
{"audio_duration_sec": null, "language": "en-US", "language_confidence": null,
 "model_variant": null, "num_global_speakers": 2, "num_sentences": 2,
 "sentences": [{"id": 0, "text": "Good evening.", "start": 1.2, "end": 2.9,
                "confidence": 0.98, "speaker_id": "w01_spk_0"}],
 "source": {"kind": "segment_lane", "asset_id": "...", "namespace": "audio.transcript",
            "alias": "production", "speaker_scope": "window", "window_count": 1}}
```

Times are seconds from the asset's timeline start (on a derived hour, the hour's first
instant), rounded to milliseconds. `words` and `word_id_range` are not written: a lane row
is a cue, and nothing downstream reads either.

- **Speaker scope.** A live hour is transcribed one Amazon Transcribe job per window, and
  each job numbers its speakers from `spk_0`, so the same label in two windows is not the
  same person. `speakerScope: window` (default) prefixes each label with the ordinal, in
  time order, of the run that wrote the row (`w03_spk_0`); a row written without a run id
  is scoped by its lane chunk. A whole-file producer has one run, so its labels stay
  consistent. `verbatim` keeps the stored label.
- **Rows dropped:** no usable time range, no positive length, or no text.
- **Empty lane.** With `failOnEmpty` off (default) the node writes an empty document and
  finishes as `skipped`; on, it fails.

Wire Load Output after it with `source: s3_uri`, `sourceUri: {{nodes.<alias>.output.uri}}`,
`segmentsPath: sentences`, `speakerField: speaker_id`, `confidenceField: confidence`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node or trigger. Supplies asset_id when 'assetId' is not configured (inputs.data.asset_id, then inputs.data.detail.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | The exported document's location and counts. Point Load Output at it with source 's3_uri', sourceUri {{nodes.<alias>.output.uri}} and segmentsPath 'sentences'. Status is 'skipped' when the lane had no usable rows; the document is still written. |
| `failure` |  | Emitted when the asset id cannot be resolved, the lane cannot be read, or the lane has no usable rows while 'failOnEmpty' is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset whose lane is exported. If blank, falls back to inputs.data.asset_id then inputs.data.detail.asset_id. |
| `laneNamespace` | Lane | `text` | config | `audio.transcript` |  | Segment lane to export. Each row's time range becomes a sentence. |
| `laneAlias` | Lane Version | `select` | config | `production` |  | Which version of the lane to read: the published one, or the one held for review. |
| `laneTextField` | Text Field | `text` | config | `label` |  | Payload field (dot path) holding each row's text. Transcript lanes store it as 'label'. |
| `laneSpeakerField` | Speaker Field | `text` | config | `speaker` |  | Payload field (dot path) holding each row's speaker label. Empty to omit speakers. |
| `speakerScope` | Speaker Scope | `select` | config | `window` |  | 'Per window' prefixes each speaker label with the ordinal of the run that wrote the row (w03_spk_0): a live hour is transcribed one Amazon Transcribe job per window, and each job numbers its speakers from spk_0, so the same label in two windows is not the same person. 'Verbatim' keeps the stored label. |
| `failOnEmpty` | Fail On Empty | `boolean` | config | `false` |  | Fail when the lane has no usable rows. Off (default): write an empty document and finish as skipped, since an hour with no speech is not an error. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes an asset's transcript segment lane as the rich JSON transcript |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
