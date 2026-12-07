# Plan Shot Windows

`shot-window-plan` · latest **1.0.0** · runs as `lambda`

> Packs a shot lane into image-bounded windows for scene-boundary reading, each with its context shot, its frames addressed against the piecewise ordinal grid and its own slice of the transcript.

Packs a shot lane into image-bounded **windows** for scene-boundary reading, and
addresses every frame in them.

### Why a window, and not a shot

Whether a shot opens a new scene cannot be answered from that shot alone — it is a
comparison against what preceded it. So a window is a run of *consecutive* shots
plus the previous window's last shot carried forward as `CONTEXT`. The context shot
is labelled as such and the prompt forbids reporting a document for it; it exists
only to make the first required shot in the window judgeable.

### How it packs

Two bounds, and the first one to bind wins:

| Bound | Default | Meaning |
|---|---:|---|
| `shotTarget` | 16 | upper bound on shots per window |
| `imageBudget` | 36 | upper bound on frames per window |

The shot count floats **downward** from `shotTarget` when long shots stack up, never
above it. Frames per shot come from a duration tier — 1 frame under 4s, 2 under 12s,
3 above — so a montage of quick cuts spends its budget on breadth and a long dialogue
shot gets enough coverage to be described.

`imageBudget` has a hard ceiling of 40, which is what `shot-window-enrichment-prompt`
declares as label/image_ref segment pairs. A larger budget is refused **here**, at plan
time, rather than silently truncated in the analyzer — a dropped frame does not error,
it produces a plausible boundary judgement made on evidence nobody knows was missing.

### Frames are addressed, not listed

`extract-frames` writes a uniform grid whose ordinal is 1-based and **global** across
the asset (it passes ffmpeg `-start_number`). That makes a time into an S3 key by
arithmetic:

```
ordinal = round(t * extractedFps) + 1
key     = {framesPrefix}/frame_{ordinal:06d}.jpg
```

No S3 listing, no pagination, no cost. Every boundary and budget rule is therefore a pure
function of a shot list, and is covered offline — including parity against the reference
planner on a real 97-shot lane across four `(shotTarget, imageBudget)` combinations.

### Where the shots come from

Two routes, and the `shots` artifact reference is the one a real pipeline uses:

| Field | Shape |
|---|---|
| `shots` | the `video.shots` lane **artifact** from `shot-detect` |
| `shotsPath` | an **inline** list of `{shot_id, start_time, end_time}` in seconds |

A thousand shots do not fit a Step Functions payload, so the lane travels as a reference.
Its rows are not the shape this planner's arithmetic speaks, and `lane_shots` is that
translation — it lives here rather than in a separate adapter node because this is the only
step that needs the times at all, and an adapter would be one more place the source rate
could be restated and drift.

Both of its translations are **silent** if got wrong, so both are refused rather than
guessed:

- **The id is `payload.shotIndex`.** `shot-detect` writes no `shotId` and no uuid. A
  renumbered id makes every document land on the wrong shot while looking well-formed.
- **The times are frames over the source rate, not seconds.** At 29.97 a 2-second shot is
  60 frames, and reading 60 as seconds moves it from frame tier 1 to tier 3 — changing the
  tier, the packing and every sample time at once. There is a test that asserts exactly
  that divergence rather than only asserting the conversion.

`shots` wins when both are set. `shotsPath` has a default, so it would otherwise shadow an
explicit reference and the plan would quietly be built over whatever happened to be on the
input.

#### `extractedFps` is required on purpose

It is deliberately **not** defaulted. A wrong rate does not fail — it addresses the
wrong pictures, and a boundary judged on the wrong evidence is indistinguishable from
one judged on the right evidence. This is not hypothetical: the reference fixture for
*Meridian* was computed at 23.976 fps while the local file runs at 29.97, so the same
timestamp maps to a frame 25% further along. Wire the value from the extraction step
that produced the grid; never type it in.

### Output

`windows[]` is the `map-items` payload — one entry per `analyze-shot-window`
invocation. Each frame in it already carries the `f0..fN` slot key the enrichment
prompt reads, the label text that introduces it, and the resolved `s3://` URI, so the
analyzer only presigns and calls. The plan also reports `window_count`, `shot_count`,
`frame_total`, `extracted_fps` and `frames_prefix`.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `shots` |  | Output of the upstream node that produced the shots. Normally shot-detect, whose lane artifact is wired into the 'shots' field; an inline list of {shot_id, start_time, end_time} at shotsPath is the alternative for a source that is not shot-detect. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `windows` |  | windows[] is the map-items payload — one entry per analyze-shot-window invocation, each carrying its shot ids, its context shot, its frames and the transcript heard over its span. Every frame already carries the f0..fN slot key the enrichment prompt reads, the label text that introduces it and the resolved s3 uri, so the analyzer only presigns and calls. window_count, shot_count, frame_total and frames_prefix describe the plan as a whole, and extracted_fps, extract_window_seconds and ordinal_margin report the grid it was addressed against — the only evidence of a correct map, since a mis-addressed frame entry is as well-formed as a correct one. |
| `failure` |  | Structured NodeError when the shot lane is missing or unusable, framesPrefix is absent, any of the three grid numbers (extractedFps, extractWindowSeconds, ordinalMargin) is absent or left as an unresolved template placeholder, the image budget exceeds what the prompt can hold, a single shot plus its context cannot fit the budget, or the transcript is unparseable or renders past the per-window byte ceiling. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `shots` | Shot Lane | `json` | config |  |  | The video.shots lane artifact from shot-detect. The normal route: a thousand shots do not fit a Step Functions payload, so the lane travels as a reference. The rows are payload.shotIndex plus FRAMES over the source rate, and this node does that conversion itself rather than needing an adapter in front of it. Leave empty to plan over an inline list at shotsPath instead; when both are set this one wins, because an explicit reference is never an accident while shotsPath has a default. |
| `framesPrefix` | Frames Prefix | `text` | config |  |  | The s3:// prefix frame-extract-plan emitted for this asset's extraction. Frames are read from it as frame_{ordinal:06d}.jpg — the other half of extract-frames' naming contract. No default: a guessed prefix addresses pictures that do not exist and every window fails at the model rather than here. |
| `extractedFps` | Extracted FPS | `number` | config |  |  | The rate the frame ordinals were written at (frame-extract-plan's extracted_fps). Deliberately NOT defaulted: a wrong rate does not error, it addresses the wrong pictures, and a boundary judged on the wrong evidence looks exactly like a boundary judged on the right evidence. |
| `extractWindowSeconds` | Extraction Window (seconds) | `number` | config |  |  | The window pitch the extraction fan-out used (frame-extract-plan's window_seconds). The ordinal grid is piecewise, one block per extraction window, so the pitch is what says which block a time falls in. Not defaulted for the same reason as the rate: reconstruct the map against 300 s while the plan ran on 120 s and every frame after the first window is mis-addressed, silently. |
| `ordinalMargin` | Ordinal Margin | `number (integer)` | config |  |  | Spare ordinals reserved at the end of every extraction window's block (frame-extract-plan's ordinal_margin). They are never written, so a plan that ignores them lands window_index * margin short and asks for a reserved gap or a frame from earlier in the programme — which is exactly how a 55-minute screener lost a window to 'Failed to download .../frame_007248.jpg'. Required rather than defaulted to 8: a copy of the producer's constant living here is a second place it can drift, and drift addresses the wrong frames without failing. |
| `shotTarget` | Shots Per Window | `number (integer)` | config | `16` |  | Upper bound on shots per window. The count floats DOWNWARD from this when long shots stack up, never above it. |
| `imageBudget` | Image Budget | `number (integer)` | config | `36` |  | Upper bound on frames per window. 40 is what shot-window-enrichment-prompt declares as its segment pairs; a larger budget is refused here rather than silently truncated in the analyzer. |
| `transcript` | Transcript | `text` | config | `` |  | load-output's output.transcript — the cues as a JSON string — sliced per window so the model can hear what is said over each one. OPTIONAL: leave it empty and every window carries an empty block, the prompt renders no transcript segment, and the judgement is the pictures-only one. Both of load-output's timeFormat spellings are accepted, so hh:mm:ss.sss and decimal seconds both place correctly. An unresolved {{...}} placeholder is refused by name rather than treated as empty, because it means a transcript was intended and silently did not arrive. |
| `shotsPath` | Shots Path | `text` | config | `shots` |  | Dot-path to an INLINE shot list on the upstream payload, for a source that is not shot-detect. Each row needs shot_id, start_time and end_time in seconds. Ignored when the 'shots' artifact reference is set. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Packs a shot lane into image-bounded windows for scene-boundary reading, each |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
