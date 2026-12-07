# Extract Lower-Third Frames (ffmpeg)

`extract-lower-third-frames` · latest **1.0.0** · runs as `lambda`

> Grabs targeted still frames from a source video with ffmpeg — several settled frames per speaker turn — cropped to the lower band where a broadcaster's name card (lower third) sits, for reading…

Grabs targeted still frames from a source video with ffmpeg — several settled frames per speaker turn — cropped to the lower band where a broadcaster's name card (lower third) sits, for reading on-screen names. Distinct from the shot-detection 'extract-frames' node (a uniform sub-second grid): this samples sparsely at speaker changes and crops. Seeks the source directly over a loopback S3 range proxy, so a single frame costs one ranged read and the video is never staged on disk. Emits a list of {time, speaker_id, frameUri} for read-lower-thirds. Does not depend on the default video pipeline's frame sequence, which runs in parallel and may not exist yet. The grabs run concurrently (default 8 at a time), so a multi-hour source finishes well inside the Lambda timeout.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `transcript` |  | Upstream payload carrying the diarization turns (segments with a start time and a speaker id) used to pick which timecodes to grab. Typically load-output's transcript. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `frames` |  | List of {time, speaker_id, frameUri} — one per selected frame (filmstrip mode adds targetTime). Fan out with map-items into analyze-image (imageUri: {{item.frameUri}}). |
| `failure` |  | Emitted when source resolution or frame extraction fails. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `source_uri` | Source URI | `text` | config | `` |  | Optional explicit s3:// URI of the source video. Leave blank to auto-resolve from the upstream payload (detail.uri / location.uri / s3_uri / bucket+key). |
| `asset_id` | Asset ID | `text` | config | `` |  | Asset the frames belong to (used for the step-folder key). Defaults to the ingest asset id resolved from the upstream payload. |
| `sourceAccepts` | Source Preference | `array` | config | `["proxy/viewing", "source/original"]` |  | Ordered representation purposes handed to the Asset Service resolver: the first entry with an eligible representation wins. Default ["proxy/viewing", "source/original"] reads the viewing proxy when one exists and the original when it does not. Per-frame cost tracks the SOURCE BITRATE, not the programme's length, because each grab reads a GOP — measured, a 45-minute 50 Mbps MXF master hit the 900 s guard without finishing 270 frames while a 95-minute 1.28 Mbps deliverable finished 588 in 274 s, and the same 45-minute asset is 17.7 GB as a master against ~395 MB as a proxy. Set ["source/original"] to read the master instead, for graphics that do not survive the proxy encode. Ignored when 'source_uri' is set. |
| `sourceRepresentationId` | Source representation (pin) | `text` | config | `` |  | Read frames from EXACTLY this representation instead of resolving by preference. Normally {{nodes.<trigger>.output.conditions.proxy.representationId}} from an Asset Conditions Trigger. Leave empty to resolve by 'sourceAccepts'. |
| `sourceVersionId` | Source version id (pin) | `text` | config | `` |  | With 'sourceRepresentationId': the version the trigger observed ({{nodes.<trigger>.output.conditions.proxy.versionId}}). If the representation has since moved to another version the node refuses rather than reading bytes the run was not triggered on — the trigger starts a new generation for the new version. |
| `segmentsPath` | Segments Path | `text` | config | `` |  | Dot-path into the input data to the list of turns (each with a start time and speaker id). Blank walks the input itself; a transcript object is unwrapped via its segments/sentences key. |
| `startField` | Start Field | `text` | config | `start` |  | Field on each segment carrying its start time in seconds. |
| `speakerField` | Speaker Field | `text` | config | `speaker_id` |  | Field on each segment carrying the speaker label; a change in this value marks a new turn. |
| `offsetsSeconds` | Settle Offsets (seconds) | `text` | config | `3,7,12` |  | Comma-separated seconds after a turn's start to grab frames — several per turn. A broadcaster cycles the story headline and the name card through the same lower-third slot, so one offset often misses the card; sampling a few (e.g. 3,7,12) catches whichever beat it is on. Offsets that would spill into the next speaker's turn are dropped. Falls back to the single Settle Offset if unset. |
| `offsetSeconds` | Settle Offset (seconds) | `number` | config | `3` |  | Legacy single settle offset, used only when Settle Offsets is unset. A name card is mid-animation at ~1.5s and settled by ~3s. |
| `cropBottomFraction` | Bottom Crop Fraction | `number` | config | `0.33` |  | Fraction of frame height, from the bottom, to keep — the band a lower third occupies. 0 disables cropping (full frame). |
| `concurrency` | Concurrency | `number` | config | `8` |  | How many frames to grab at once. Extraction is I/O bound on ranged reads of the source, so overlapping them is what keeps a long programme inside the Lambda timeout: measured 0.713 s/frame serially, a 3-hour source needs ~1170 frames (~836 s) against a 900 s hard ceiling that cannot be raised. Clamped to 1..16, and never more workers than frames. Set 1 to grab serially. |
| `maxFrames` | Max Frames | `number (integer)` | config | `40` |  | Upper bound on the number of frames grabbed per asset. |
| `frameSource` | Frame Source | `select` | config | `decode` |  | 'Decode' grabs frames from the video with ffmpeg (1.3.0 behaviour). 'Filmstrip' reads no video: it chooses frames already captured into the asset's still/filmstrip (a live hour's, from append-window-filmstrip) and emits their lower-third crops in place. |
| `filmstripRepresentationId` | Filmstrip Representation | `text` | config | `` |  | Filmstrip mode: the filmstrip to read. Empty resolves the asset's still/filmstrip. |
| `filmstripComponentRole` | Filmstrip Frames Component | `text` | config | `frames.ocr` |  | Filmstrip mode: the frames component that supplies frameUri, under the same file name as the index's scrub frame. The default is the 960 px lower-third crop; the scrub frames are too small to read a name card from. |
| `filmstripToleranceSeconds` | Filmstrip Tolerance (seconds) | `number` | config | `1.5` |  | Filmstrip mode: a target with no captured frame this close is dropped; also how near a turn must start to name a frame's speaker when no segment covers it. |
| `frameSelection` | Frame Selection | `select` | config | `nearest_turn` |  | Filmstrip mode: 'Nearest each turn' matches every settle offset of every speaker turn to the nearest captured frame. 'Every frame', 'Every Nth frame' and 'Every T seconds' choose captured frames directly; each takes the speaker of the transcript segment covering it (else the nearest turn within the tolerance) and is dropped when it has none. |
| `selectionEveryN` | Every Nth | `number (integer)` | config | `5` |  | N for 'Every Nth frame': frames 0, N, 2N, … in time order. |
| `selectionEverySeconds` | Every T Seconds | `number` | config | `10` |  | T for 'Every T seconds': the first captured frame at or after each multiple of T on the asset's timeline. |
| `capStrategy` | Cap Strategy | `select` | config | `first` |  | How maxFrames is applied to the time-ordered targets: 'First' keeps the first maxFrames (1.3.0); 'Even' keeps maxFrames spread evenly over all of them, so a long programme's later turns are read too. |
| `fromMs` | From (ms) | `text` | config | `` |  | Keep only targets at or after this point, in ms on the asset's timeline. Blank: from the start. The live-hour incremental pipeline passes the start of the stretch a run analyses. |
| `toMs` | To (ms) | `text` | config | `` |  | Keep only targets before this point, in ms on the asset's timeline. Blank: to the end. |
| `maxFramesPerWindow` | Most Frames Per Window | `number (integer)` | config | `0` |  | Caps the targets of each window (Window Length) with the cap strategy, so the cap follows the analysed stretch instead of the whole asset. 0 turns it off; Most Frames still bounds the run. |
| `windowSeconds` | Window Length (seconds) | `number` | config | `60` |  | The window grid Most Frames Per Window caps on, from the timeline start. 60 is a live source's window. |
| `frameWidth` | Frame Width (px) | `number (integer)` | config | `960` |  | Width to scale each grabbed frame to (aspect preserved). 0 keeps the source width. |
| `failOnEmpty` | Fail On Empty | `boolean` | config | `false` |  | Fail the node when no segments are found. Off by default: the transcript lane still works even if no frames are produced. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Grabs targeted still frames from a source video with ffmpeg — several settled |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
