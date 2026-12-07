# Vocal Activity Regions

`vocal-activity-regions` · latest **1.0.0** · runs as `lambda`

> Derives transcription spans from where the singing actually is, by reading frame energy on the separated vocal stem's 16 kHz mono ASR derivative.

Derives transcription spans from where the singing actually is, by reading frame energy on the separated vocal stem's 16 kHz mono ASR derivative. Feeds the `regions` the transcriber already accepts, so no other node changes. WHY: Whisper's long-form algorithm cuts fixed 30-second windows, and a boundary landing mid-phrase or inside an instrumental gap hands the decoder a window that begins or ends on something other than speech — the documented trigger for its worst failure, emitting one phrase forever with plausible timestamps. Measured here, three of four assets tripped the repetition threshold (compression ratio > 2.4, openai/whisper's own value) on BOTH whisper-small and whisper-large-v3-turbo, so the cut points rather than the acoustic model are the problem. This is the long-form method from 'Exploiting Music Source Separation for Automatic Lyrics Transcription with Whisper' (ICME 2025 Workshop AI for Music, arXiv:2506.15514), which reports a consistent WER reduction against Whisper's native long-form algorithm and state of the art for an open source system on Jam-ALT with no training. NOT TO BE CONFUSED with the two other things this pipeline calls segmentation: Demucs SOURCE separation splits by instrument and emits no timing at all, and MUSIC regions say where in the asset there is music — one span covering everything on a two-minute clip. This says where someone is singing, many spans inside one music region. Separation is what makes energy sufficient rather than redundant: on the mix, energy tracks the drums; on the isolated stem it tracks the voice, so a learned VAD would add weights to stage and a cold start to pay in order to re-establish a distinction the stem already makes.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The audio-normalize output for the separated vocal stem — its asr_derivative.uri is the 16 kHz mono WAV the transcriber will read |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | regions [{startMs, endMs}] in asset time, plus region_count, voiced_ms and total_ms for observability |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `label` | Label | `text` | wired |  |  | Display label on the canvas. |
| `audioS3Uri` | Audio S3 Uri | `text` | wired | `` |  | Override the audio to analyse. Defaults to the upstream asr_derivative.uri, which is deliberate: analysing the exact bytes the transcriber reads means a boundary cannot drift from the audio it is applied to, and a few frames of drift is what clips a consonant. |
| `offsetMs` | Offset Ms | `number (integer)` | wired | `0` |  | Where this audio starts in the asset. Added once, after every threshold and merge decision, so the region arithmetic lives in one place — a double-applied offset is invisible in the output. |
| `silenceRatio` | Silence Ratio | `number` | wired | `0.02` |  | Fraction of the loudest frame below which a frame counts as silence. Relative, not absolute dBFS: a stem's level depends on the mix and the separator, so any fixed threshold is right for one track and wrong for the next. |
| `mergeGapMs` | Merge Gap Ms | `number (integer)` | wired | `600` |  | Gaps shorter than this do not split a span. A breath between lines is not a boundary, and splitting on one yields two windows whose halves each start mid-sentence — the failure this node removes. Longer than a breath, shorter than an instrumental rest. |
| `minSpanMs` | Min Span Ms | `number (integer)` | wired | `350` |  | Spans shorter than this are dropped. Energy that brief is a cymbal bleeding through the separation or a click, not a lyric, and transcribing it invites a hallucinated word with a confident timestamp. |
| `minWindowMs` | Min Window Ms | `number (integer)` | wired | `6000` |  | Floor on the audio handed to the decoder. Whisper pads anything under its 30 s window with silence, so a 1 s span arrives as 1 s of singing followed by 29 s of nothing — a near-empty window, which is the same hallucination trigger this node exists to remove. Measured on one asset before this floor existed: spans of 4 s and under produced 23.0 chars/s against 4.7 chars/s for spans over 10 s, and the transcript's compression ratio went from 2.95 to 10.94 (runaway repetition) purely from the short spans. Short spans are EXPANDED to this length rather than dropped, because dropping loses a real sung line while the audio either side of a phrase is instrumental the decoder simply will not transcribe — so widening costs nothing and gives it context. Spans that overlap after widening are merged, since overlapping spans would hand the same audio to the decoder twice and duplicate cues. |
| `padMs` | Pad Ms | `number (integer)` | wired | `250` |  | Padding on each edge. A sung onset ramps up from below the threshold, so a boundary exactly at the crossing clips the first consonant; likewise a decaying vowel at the end. |
| `maxSpanSeconds` | Max Span Seconds | `number` | wired | `28.0` |  | Ceiling on one span. Whisper's receptive field is 30 s and the runner chunks anything longer at fixed offsets, reintroducing the arbitrary cut this node exists to remove. A span over the ceiling is split at its QUIETEST frame rather than its midpoint, because the point of this node is that cuts land where nobody is singing. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Derives transcription spans from where the singing actually is, by reading |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
