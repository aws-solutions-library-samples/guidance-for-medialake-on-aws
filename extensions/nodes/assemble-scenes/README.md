# Assemble Scenes

The **fold** of the scene-extraction fan-out. `shot-window-plan` packs the shot lane into
windows, `analyze-shot-window` reads one window per Map iteration, and this node puts the
answers back together into a `structure.scenes` lane.

It reads the map **manifest**, not the Map's output — `map-items` keeps per-chunk outputs
out of its own output, so the manifest is the only place the chunk documents are named.

## Grouping starts from the model's flags

A scene runs from one `starts_new_scene: true` to the shot before the next one. No
clustering. The judgement was already made, per shot, by the model that could see the
pictures; forming a second opinion here would form it on less evidence.

A few narrow rules then **remove** boundaries, never add one. Each is a parameter, and every
boundary a rule overrode is listed in its scene's `absorbed_boundaries` and, by rule, in the
output's `absorbed_boundaries_by_rule`:

| Rule | Parameter | Absorbs |
|---|---|---|
| weak | `mergeWeakBoundaries` | a subject change in an unchanged place, and a run of placeless graphics |
| window edge | `mergeAtWindowEdge` | a `location_change` on a window's first shot whose own `setting` repeats the shot before it |
| similarity | `centroids`, `similarityMergeThreshold`, `similarityLookbackShots` | a cut whose two sides look like one set-up in `shot-detect`'s shot centroids (best cosine of the opener's first two shots against the previous scene's last four, at least 0.7) |

The similarity rule never overrides `after_black`, `graphics_boundary` or `time_change`, and
it is off unless `centroids` is wired. Measured on four runs of a 55-minute drama against a
77-scene reference, the window-edge and similarity rules together took mean F1 from 0.541 to 0.571 (precision
0.553 to 0.661, recall 0.530 to 0.503). The numbers per threshold are in the handler at
`DEFAULT_SIMILARITY_MERGE_THRESHOLD`.

**A shot with no document never opens a scene.** Its flag is *missing*, not false. Treating
missing as "starts" would invent a boundary out of a coverage gap, and the result is
indistinguishable in the output from a boundary the model actually saw. The shot is still a
member of its scene, and it is listed in that scene's `shotsGap` so a reader deciding
whether to trust the attributes knows what the vote did not see.

## Attributes are aggregated in code, never read off one shot

The prompt deliberately tells the model **not** to be consistent across windows. The cost
is drift inside a scene — the same room came back as `police_office` in one window and
`detective_office` in the next on real material — and the fix belongs here, where it is
deterministic: majority vote across the scene's members for `setting`, `timeOfDay` and
`sentiment`.

The tie-break is **count descending, then value ascending**. Without it a two-two split
follows dict ordering and the same asset re-enriches to a different answer. Lists union in
first-seen order; `brands` and `named_entities` dedupe on `name` and the first occurrence
keeps its evidence.

## People are joined by time, never by name

The model is never asked who anyone is. Every `appearances.people` row that overlaps the
scene by at least `minOverlapSeconds` contributes its already-resolved `payload.personId`,
ranked by overlap descending then id so the row is byte-identical on a re-run.

Matching on names would mint a duplicate entity for every spelling and casing variant, and
would attribute a person to a scene on the model's say-so rather than on face recognition's.
A row with no `personId` is skipped, not an error: `face-name` writes the key **absent**
(never null) for a cluster nobody could name, so an unidentified face is the normal case.

## The appearances arrive as an artifact, and why there is no lane read

`appearances` is an `appearances.people` **artifact** produced in the same execution. The
more natural source would be the lane at `production` — durable asset state a prior
`person-identity-pipeline` run landed — and this node cannot read it.

**AR-5** reserves the scope owner's segment plane to the dedicated metadata nodes
(`update-asset-metadata`, `update-entity-metadata`), enforced by
`extensions/nodes/tests/test_metadata_write_exclusivity.py`, whose forbidden-pattern list
matches `/assets/*/segments` regardless of direction. No node in this repository reads a
lane; every lane consumer reads the upstream artifact reference instead.

A paging lane read was implemented here and reverted when that gate caught it. It is
recorded rather than retried, because the shape of the answer matters: consuming durable
asset state is a capability the middleware does not offer a node, and giving it one is a
platform decision rather than something to route around with a renamed variable. Until
then, a pipeline that wants the correlation has to carry a face branch in its own
execution — which is a Map history budget question, because that budget is validated per
map and consumed per execution.

`appearances_source` on the output reports which route was used (`artifact` or `none`), so
a run that named nobody says why.

## The two timebases

This is the subtlest thing in the node, and the one that fails silently:

| Lane | `timeRange` |
|---|---|
| `video.shots` | **frames** over the source rate (`30000/1001`) |
| `appearances.people` | **seconds** at rate `1.0` |

`value / rate` is the only expression correct for both, and one helper reads both so they
cannot end up compared on different scales. An overlap test that treated a frame number as
a second would place every person in the first fraction of the programme — a plausible
answer, not an error. A `timeRange` that is not an OTIO pair is **refused** rather than
defaulted to zero, because zero overlaps the first scene.

The scene lane is written back on the **shot lane's** timebase (frames over the source
rate), so a scene lines up with its own first shot in the timeline and nothing is lost to
the repeating decimal at 29.97.

## `mood` is declared on the schema and cannot be written

`scene-segment-schema` declares `label`, `confidence`, `notes`, `summary` and `mood`.
The platform catalog defines `mood` as an `enum` with **no allowed values**, which compiles
to `{"type": "string", "enum": []}` — a constraint no value satisfies. Writing it fails the
*whole* lane batch wherever the namespace is pinned, and the failure names the field rather
than this reasoning. Verified by compiling the field. The free-text equivalent travels as
`summary`.

Fields the schema does not declare — `sceneIndex`, `setting`, `timeOfDay`, `sentiment`,
`personIds`, `shotsGap`, … — are written anyway and **do persist**: the compiled segment
schema is open. What they do not get is indexing; an unbound field is not searchable,
filterable or facetable. Making them so needs catalog field ids and a new schema version,
which is a platform change rather than a node one.

## The inline list, and its optional bound

`scene_records` travels on the output as well as in the artifact, because a downstream
`map-items` resolves a dot-path on the upstream payload — it cannot read an artifact. The
output reaches the next node through this node's `output.json` on S3, not through Step
Functions state, so the 256 KB state limit does not apply. `maxInlineBytes` is an optional
operator bound (default 0, no bound); above it the node refuses with a message naming the
node, the size and the knob. The lane artifact
is written first and holds every scene either way.

## What is refused rather than closed over

Every one of these would otherwise produce a plausible-looking lane:

- **zero chunks** — `shot-window-plan` never emits an empty plan, so no chunks means the
  Map never ran; publishing one scene over a two-hour programme is worse than failing,
- **a missing chunk output** — skipping it merges the shots either side into one scene
  rather than leaving a visible hole,
- **a chunk still carrying a job handle** — the analyzer ran `async` and nothing folded the
  job back,
- **one shot reported by two windows** — windows share only a `CONTEXT` shot, which the
  prompt forbids reporting, so the second answer would overwrite the first,
- **a shot id the lane does not contain** — the analyzer and the planner were run against
  different shot lanes,
- **shot rows that disagree about the source rate** — one was written on another timebase
  and its times are wrong by that ratio,
- **a duplicate `shotIndex`** — two rows claim one shot, so the scene's times are ambiguous,
- **an unresolved `{{…}}` placeholder** — reported as the literal placeholder, because the
  generic JSON error names a column number and nothing else.

## Parity

The grouping, the votes and the unions are a port of
`shot-metadata-enrichment-on-aws/lib/scene_assembly.py`, and the tests assert parity
against that module on the real 97-shot *Meridian* lane: 22 scenes, two deliberate gaps,
identical groupings, times, votes and unions. The tests skip — visibly — when the source
checkout is absent.
