# Scene Extraction — Episodic

Finds scene boundaries in episodic content by reading whole **windows** of consecutive
shots with a vision model, publishes the `structure.scenes` lane, and materialises each
scene as an entity linked to the asset and to the people who are in it.

## The chain

```
manual_trigger
  → extract_plan        frame-extract-plan
  → extract_windows     map-items ──▶ extract_frames
  → shot_plan           shot-plan
  → embed_batches       map-items ──▶ shot_embed
  → shot_detect         shot-detect
  → store_centroids     store-embeddings
  → write_shots         update-asset-metadata   (video.shots)
  → load_transcript     load-output             (speech.diarization)
  → window_plan         shot-window-plan
  → analyze_windows     map-items ──▶ analyze_window   (one vision call per window)
  → assemble_scenes     assemble-scenes
  → write_scenes        update-asset-metadata   (structure.scenes)
  → scene_items         map-items ──▶ materialize_scene
```

That is the scene spine; the face branch that names the people in each scene runs in the
same chain and is omitted here. Still one chain, and every fan-out is a `map-items`.

## Why a window and not a shot

Whether a shot opens a scene is a comparison against what preceded it, so it cannot be
answered from that shot alone. A window is a run of consecutive shots plus the previous
window's last shot carried forward as `CONTEXT` — labelled as such, and the prompt forbids
reporting a document for it. It exists only to make the window's first required shot
judgeable.

Measured on a real 97-shot lane: the first window opened a new scene at the black frame,
continued through a seven-shot montage, cut at a location change, and correctly kept a
shot/reverse-shot dialogue run as a **single** scene. The next window resolved its first
shot as `continues_previous` via the carried context shot.

## Why the graph is a single chain

Any `map-items` in the graph forces the ASL generator down the sequential path, where each
state gets one `Next`. A node with two outbound edges therefore has its second successor
**silently orphaned**, and `CreateStateMachine` then refuses the entire state machine as
unreachable, so a graph shaped that way does not deploy.

Every node here reads its real inputs from `{{nodes.*.output.*}}` expressions, so the
edges only impose order. `load_transcript → window_plan` is an ordering edge, not a data
edge: `window_plan` reads `{{nodes.shot_detect.output.shots}}` for the shot lane and
`{{nodes.load_transcript.output.transcript}}` for the cues, both by expression.

## Why the transcript is in the window pass

A reverse angle and a cut to another room are both just a new framing, so the frames alone
cannot separate them. A sentence running **across** the cut is direct evidence the action
did not stop — measured on a 55-minute screener, 23 of its 82 boundaries have a sentence
straddling them. `load_transcript` reads the asset's `speech.diarization` lane,
`shot-window-plan` slices the cues to each window's span by **overlap** so the straddling
sentence is kept, and the prompt reads them as its `transcript` slot and may answer
`continues_conversation`.

It is in the window pass and not at scene level because at scene level it would not have
fixed the defect that motivated it: the three-scene seafront montage that exposed the
problem contains **zero** sentences. A scene-level transcript annotates a scene that has
already been cut wrongly.

Speech can argue **against** a boundary and never for one, which is why there is only one
new reason and it is on the false side. A change of topic or speaker is true of most cuts
inside one scene; the readings that do open a scene are already `time_change` and
`new_line_of_action`.

This makes a `speech.diarization` namespace a **prerequisite**: a missing
namespace fails the run at `load_transcript` rather than quietly judging on pictures, which
would be indistinguishable from having had the transcript. A diarized but silent programme
still produces scenes.

## Why it re-detects shots

`shot-window-plan` needs the shot lane as an **artifact**, and the artifact behind a
published `video.shots` lane belonged to the run that published it. Detection is cheap next
to the vision calls, so the duplication buys self-containment.

The front half could go once a node can read a segment lane back into a run.

## Who is in a scene

The face branch extracts its own frames at `face_frame_fps`, detects, tracks and clusters
faces, and `face_name` names the clusters it recognises as public figures when
`enable_celebrity_naming` is on. `collect_people` finds or creates a Person entity for each
named cluster. `assemble-scenes` joins the named clusters against that lookup and lists a
person on a scene when their presence overlaps it by at least `scene_person_min_overlap`
seconds, and `materialize_scene` writes one `has-participant` edge per listed person.

`assemble_scenes` reports `appearances_source` (`named_clusters`, `artifact` or `none`), so a
run that named nobody **says** so rather than looking like a programme with no identified
people in it.

Correlation is by time overlap against the resolved `personId`, **never** by name: matching
on names would mint a duplicate entity for every spelling and casing variant, and would
attribute a person to a scene on the model's say-so rather than on face recognition's. It
is covered by tests, including across the two timebases (`video.shots` is frames over the
source rate, appearances are seconds at rate 1.0).

Scene → person edges use `materialize-entity-graph`'s `entityIdPath` endpoint, which
is also what makes the entity fan-out safe to parallelise: a name-resolved target is
find-or-create, so concurrent iterations would all read "not linked" and all create it,
while a known id has no create step to race on.

## What a run delivers

The `structure.scenes` lane, the scene entities keyed on a stable external id, the
asset → scene edges, and a scene → person edge for each recognised person in a scene.

## Attribute drift is expected

The prompt deliberately tells the model **not** to be consistent across windows — asking
for consistency invites invented continuity it cannot see. The cost is drift inside a scene
(the same room came back as `police_office` in one window and `detective_office` in the
next, on real material) and it is corrected by majority vote across the scene's members in
`assemble-scenes`, where it is deterministic, with a (count desc, value asc) tie-break so
the same inputs always produce the same scene document.

## Split scenes are merged on evidence, not on labels

`assemble-scenes` receives `shot_detect`'s centroids. It absorbs a
`location_change` on a window's first shot that repeats the place of the shot before it (the
window seam), and a boundary whose two sides look like one set-up (cosine 0.7 or more,
never across `after_black`, `graphics_boundary` or `time_change`). Each absorbed boundary is
listed on its scene. Replayed over four stored runs of the calibration episode this took
mean boundary F1 against the external reference from 0.541 to 0.571. A person followed
along a street still comes back as several scenes: the frames differ, and the fix for that
belongs in the prompt.

## Cost

The vision calls dominate: roughly 750 tokens per image, so a 23-image window measured
~17.5k input and ~1.8k output tokens. The knobs, in the order worth reaching for:

| Variable | Default | Effect |
|---|---:|---|
| `window_image_budget` | 36 | frames per window — the direct cost multiplier |
| `window_shot_target` | 28 | shots per window; fewer windows, more context each (16 was measured and did not help) |
| `window_concurrency` | 10 | parallel vision calls; lower this first on throttling |
| `coarse_fps` | 4 | extraction density; **also the detector's calibration** |

`window_image_budget` is capped at 40, which is what `shot-window-enrichment-prompt`
declares as label/image_ref segment pairs. A larger budget is refused at plan time rather
than truncated at the model, because a dropped frame does not error — it produces a
plausible boundary judgement made on evidence nobody knows was missing.

## Prerequisites

- a `proxy/viewing` representation, which the default video pipeline registers — without
  it `frame-extract-plan` has nothing to extract from and fails by name;
- a `speech.diarization` namespace on the asset (see above);
- `scene-entity-type` and `contains-scene-relationship-type` imported;
- `has-participant-relationship-type` imported, which admits `scene` as a source — an
  endpoint naming a type the route does not admit is refused at link time.

Not auto-deployed: a run makes one vision call per window and publishes entities, so
starting it is a deployer's decision.

## Window failures are tolerated to 10%

A failed window is a coverage gap the assembler records in the scene's `shotsGap`; failing
the whole run for one model error after paying for every other window would be worse.
Beyond 10% the run fails, because a lane assembled over that many gaps is not worth
publishing.

## The iteration caps, and the ~10-hour ceiling

Six fan-outs share **one** execution history. The Map budget is validated per map but
consumed per execution, so every map can pass its own check while together they leave
nothing for the rest of the chain or its retries. Each cap therefore follows from content
length rather than from a default:

| Map | Cap | Arithmetic |
|---|---:|---|
| `extract_windows` | 120 | × 300 content-seconds = 10 hours |
| `embed_batches` | 1000 | batches follow shot-plan's coarse-frame batching, not the shot count |
| `analyze_windows` | 350 | ~8.2 shots/min at 16 shots/window ≈ 310 windows over 10 hours |
| `scene_items` | 1100 | ~5 shots per scene on the reference lane ≈ 980 scenes |
| `face_extract_windows` | 500 | face-frame extraction windows |
| `face_windows` | 1000 | face-detection batches |

A longer asset **fails with the cap named**, rather than exhausting the execution history
part-way through.

## What is not measured

No end-to-end run against a deployed environment. What is: the body compiles through the
real `validate_graph` / `validate_connections` / reachability / ASL generators; the
multi-image prompt was validated through a real render and a real model call; and
`assemble-scenes` is asserted at parity with the reference assembler on the real 97-shot
lane.
