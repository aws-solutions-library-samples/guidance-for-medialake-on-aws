# Load Output

`load-output` · latest **1.0.0** · runs as `lambda`

> Fetches a timed document a prior stage produced (currently JSON) and normalizes it twice from one read: into prompt-ready cues for an LLM node (analyze-text / generate-text), and into a write-ready…

Fetches a timed document a prior stage produced (currently JSON) and normalizes it twice from one read: into prompt-ready cues for an LLM node (analyze-text / generate-text), and into a write-ready segment batch for an Update Asset Metadata step running grain=segments. Handles two source shapes. FLAT (default): one record per interval, as a diarized transcript emits. GROUPED (set groupPath): the label lives on a parent entity and the times on its children, as face recognition emits with people[] -> appearances[]; the cross-product is expanded, optionally coalescing fragments closer than mergeGapSeconds, and re-sorted chronologically. The document location comes either from a metadata namespace the asset already carries (read the bucket+key fields, e.g. the namespace an external step wrote) or from an explicit s3:// URI. This is the bridge an out-of-band producer needs: a foreign state machine hands downstream only POINTERS to the files it wrote, and Update Asset Metadata resolves its items path inside the payload with no S3 access of its own, so without this node the intervals can never reach the segment plane. Times are emitted twice on purpose - formatted in the prompt cues, and numeric OTIO {start_time, duration} in the segment batch, which is what the segment write requires. The cueIds setting numbers the prompt cues (an integer id, each cue's position) for prompts that ask for evidence by cue id.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node or trigger. Supplies asset_id when 'assetId' is not configured (inputs.data.asset_id, then inputs.data.detail.asset_id). |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Carries output.transcript (JSON string of cues), output.text (plain 'speaker: text' lines), output.cue_count, output.total_duration, output.transcript_duration, output.chunk_start_time, output.chunk_end_time. Downstream LLM nodes map these into prompt variables, e.g. {{nodes.<alias>.output.transcript}}. It also carries output.segments — the write-ready batch of {timeRange, payload} items for an Update Asset Metadata step with grain=segments (point its Items Source Path at 'segments') — plus output.segment_count, output.clamped_count and output.dropped_count. |
| `failure` |  | Emitted when the asset id cannot be resolved, the metadata pointer/source URI cannot be read, or no usable cue is produced while 'failOnEmpty' is on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config | `` |  | The asset whose transcript is loaded. If blank, falls back to inputs.data.asset_id then inputs.data.detail.asset_id. Required for 'asset_metadata' source mode. |
| `source` | Source | `select` | config | `asset_metadata` |  | Where the transcript comes from. 'Asset metadata' reads a metadata namespace the asset already carries and derives the s3 location from its fields. 'S3 URI' uses an explicit s3:// URI (with {{...}} upstream references). 'Segment lane' reads a timeline lane the asset carries (audio.transcript by default), so a transcript method works on any producer's transcript: Amazon Transcribe, native diarization, or a corrected one. |
| `laneNamespace` | Lane | `text` | config | `audio.transcript` |  | Segment lane to read in 'Segment lane' mode. Each row's time range becomes a cue; its text and speaker come from the fields below. |
| `laneAlias` | Lane Version | `select` | config | `production` |  | Which version of the lane to read: the published one, or the one held for review. |
| `laneTextField` | Text Field | `text` | config | `label` |  | Payload field (dot path) holding each row's text. Transcript lanes store it as 'label'. |
| `laneSpeakerField` | Speaker Field | `text` | config | `speaker` |  | Payload field (dot path) holding each row's speaker id. Empty to omit speakers. |
| `metadataNamespace` | Metadata Namespace | `text` | config | `` |  | Metadata namespace on the asset to read in 'Asset metadata' mode (e.g. 'diarization'). |
| `metaVersion` | Metadata version (pin) | `text` | config | `` |  | Read the pointer from EXACTLY this version of the metadata namespace instead of the current production value. Normally {{nodes.<trigger>.output.conditions.<id>.metaVersion}} from an Asset Conditions Trigger, so the consumer reads the diarization the trigger fired on even if the producer re-ran meanwhile. Leave empty to read current. |
| `bucketField` | Bucket Field | `text` | config | `` |  | Field in the metadata namespace holding the S3 bucket (e.g. 'diarization_output_bucket'). Used with 'Key Field' to compose the s3 URI. |
| `keyField` | Key Field | `text` | config | `` |  | Field in the metadata namespace holding the S3 key of the transcript document (e.g. 'diarization_transcript_key'). |
| `uriField` | URI Field | `text` | config | `` |  | Optional field in the metadata namespace holding a full s3:// URI to the transcript. When set and present, it wins over Bucket Field + Key Field. |
| `sourceUri` | Source URI (S3) | `text` | config | `` |  | s3://bucket/key of the transcript document when source is 'S3 URI'. Supports {{nodes.*}} expressions. |
| `format` | Format | `select` | config | `json` |  | Source document format. Only 'JSON' is supported; VTT/SRT are reserved for future presets. |
| `segmentsPath` | Records Path | `text` | config | `` |  | Dot-path to the cue array in the JSON document (e.g. 'sentences'). Empty means the document root is the array. |
| `startField` | Start Field | `text` | config | `start` |  | Field holding each cue's start time (e.g. 'start'). |
| `endField` | End Field | `text` | config | `end` |  | Field holding each cue's end time (e.g. 'end'). |
| `speakerField` | Speaker Field | `text` | config | `speaker_id` |  | Optional field holding the speaker id (e.g. 'speaker_id'). |
| `confidenceField` | Confidence Field | `text` | config | `` |  | Optional field on each record holding a per-cue confidence (e.g. 'confidence'). Carried onto the segment batch's payload.confidence, which the seeded segment schemas declare as a filterable number. Leave blank when the producer does not report one — an invented value would assert a certainty nothing measured. |
| `textField` | Text Field | `text` | config | `text` |  | Field holding each cue's text (e.g. 'text'). |
| `timeUnit` | Time Unit | `select` | config | `seconds` |  | Unit of the source start/end values. |
| `timeFormat` | Output Time Format | `select` | config | `hms` |  | Format of the emitted start_time/end_time and the duration scalars. 'hh:mm:ss.sss' lets a prompt echo exact cue boundaries; 'seconds' emits decimal seconds. |
| `cueIds` | Number The Cues | `boolean` | config | `false` |  | Give every transcript cue an integer id, its position in the transcript, for prompts that ask for evidence by cue id (the interview prompts do). Off: cues carry no id. |
| `durationSeconds` | Total Duration Override (seconds) | `number` | config | `0` |  | Optional override for total_duration. When 0/empty, the asset's probed duration is used (falling back to the last cue end). |
| `failOnEmpty` | Fail On Empty | `boolean` | config | `true` |  | Treat 'no usable cues produced' as a failure (default). Turn off to emit an empty transcript and skip. |
| `groupPath` | Group Path | `text` | config | `` |  | Dot-path to an array of parent entities, each carrying its own list of intervals (e.g. 'people' for a face-recognition document). Setting this switches the node to GROUPED mode, where the label comes from the parent and the times from the children. Leave empty for a flat one-record-per-interval document such as a diarized transcript. |
| `groupLabelField` | Group Label Field | `text` | config | `` |  | GROUPED mode only. Field on the parent whose value labels every interval it owns (e.g. 'name' -> the recognized person). Written to the segment payload's 'label', the field the Segment Metadata tab renders and search indexes. |
| `groupConfidenceField` | Group Confidence Field | `text` | config | `` |  | GROUPED mode only. Field on the parent carrying the match confidence (e.g. 'confidence'). Applied to every interval of that parent. Left unset when the producer reports none - an unnamed cluster has no confidence to assert, and inventing one would be a lie in the segment plane. |
| `mergeGapSeconds` | Merge Gap (seconds) | `number` | config | `0` |  | Coalesce consecutive intervals of the same group separated by at most this many seconds. Face recognition emits one appearance per sampled frame window, so a single continuous on-screen run arrives as hundreds of sub-second fragments; merging turns them back into readable spans. 0 disables merging and writes every interval as produced. |
| `confidenceScale` | Confidence Scale | `select` | config | `unit` |  | Scale of the producer's confidence values. Face recognition reports 0..100 (99.11) while diarization reports 0..1, and both land in the same 'confidence' schema field - pick 'percent' to normalize so one number means one thing across every lane. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Fetches a timed document a prior stage produced (currently JSON) and |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
