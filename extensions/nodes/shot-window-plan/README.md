# Plan Shot Windows

Packs a shot lane into image-bounded **windows** for scene-boundary reading, and
addresses every frame in them.

## Why a window, and not a shot

Whether a shot opens a new scene cannot be answered from that shot alone — it is a
comparison against what preceded it. So a window is a run of *consecutive* shots
plus the previous window's last shot carried forward as `CONTEXT`. The context shot
is labelled as such and the prompt forbids reporting a document for it; it exists
only to make the first required shot in the window judgeable.

## How it packs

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

## Frames are addressed, not listed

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

## Where the shots come from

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

### `extractedFps` is required on purpose

It is deliberately **not** defaulted. A wrong rate does not fail — it addresses the
wrong pictures, and a boundary judged on the wrong evidence is indistinguishable from
one judged on the right evidence. This is not hypothetical: the reference fixture for
*Meridian* was computed at 23.976 fps while the local file runs at 29.97, so the same
timestamp maps to a frame 25% further along. Wire the value from the extraction step
that produced the grid; never type it in.

## Output

`windows[]` is the `map-items` payload — one entry per `analyze-shot-window`
invocation. Each frame in it already carries the `f0..fN` slot key the enrichment
prompt reads, the label text that introduces it, and the resolved `s3://` URI, so the
analyzer only presigns and calls. The plan also reports `window_count`, `shot_count`,
`frame_total`, `extracted_fps` and `frames_prefix`.
