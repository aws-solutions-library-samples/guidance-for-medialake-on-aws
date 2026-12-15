# Assemble Scenes

`assemble-scenes` · latest **1.0.0** · runs as `lambda`

> Folds the shot-window fan-out into a structure.scenes lane: groups shots on the model's flags, absorbs a few spurious boundaries, votes scene attributes and joins people by time.

The **fold** of the scene-extraction fan-out. `shot-window-plan` packs the shot lane into
windows, `analyze-shot-window` reads one window per Map iteration, and this node puts the
answers back together into a `structure.scenes` lane.

It reads the map **manifest**, not the Map's output — `map-items` keeps per-chunk outputs
out of its own output, so the manifest is the only place the chunk documents are named.

### Grouping starts from the model's flags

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

### Attributes are aggregated in code, never read off one shot

The prompt deliberately tells the model **not** to be consistent across windows. The cost
is drift inside a scene — the same room came back as `police_office` in one window and
`detective_office` in the next on real material — and the fix belongs here, where it is
deterministic: majority vote across the scene's members for `setting`, `timeOfDay` and
`sentiment`.

The tie-break is **count descending, then value ascending**. Without it a two-two split
follows dict ordering and the same asset re-enriches to a different answer. Lists union in
first-seen order; `brands` and `named_entities` dedupe on `name` and the first occurrence
keeps its evidence.

### People are joined by time, never by name

The model is never asked who anyone is. Every `appearances.people` row that overlaps the
scene by at least `minOverlapSeconds` contributes its already-resolved `payload.personId`,
ranked by overlap descending then id so the row is byte-identical on a re-run.

Matching on names would mint a duplicate entity for every spelling and casing variant, and
would attribute a person to a scene on the model's say-so rather than on face recognition's.
A row with no `personId` is skipped, not an error: `face-name` writes the key **absent**
(never null) for a cluster nobody could name, so an unidentified face is the normal case.

### The appearances arrive as an artifact, and why there is no lane read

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

### The two timebases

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

### `mood` is declared on the schema and cannot be written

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

### The inline list, and its optional bound

`scene_records` travels on the output as well as in the artifact, because a downstream
`map-items` resolves a dot-path on the upstream payload — it cannot read an artifact. The
output reaches the next node through this node's `output.json` on S3, not through Step
Functions state, so the 256 KB state limit does not apply. `maxInlineBytes` is an optional
operator bound (default 0, no bound); above it the node refuses with a message naming the
node, the size and the knob. The lane artifact
is written first and holds every scene either way.

### What is refused rather than closed over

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

### Parity

The grouping, the votes and the unions are a port of
`shot-metadata-enrichment-on-aws/lib/scene_assembly.py`, and the tests assert parity
against that module on the real 97-shot *Meridian* lane: 22 scenes, two deliberate gaps,
identical groupings, times, votes and unions. The tests skip — visibly — when the source
checkout is absent.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `window_results` |  | Output of the map-items node that fanned analyze-shot-window out. Only its manifest_uri is used: map-items keeps per-chunk outputs out of its own output, so the documents are read from the manifest. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `scenes` |  | scenes is the {uri, total_items, sha256} reference to the structure.scenes lane rows for update-asset-metadata's itemsSourceUri. scene_records is the same scenes inline, which is what a downstream map-items can iterate — it cannot read an artifact. Also reports scene_count, shots_gap_count, scene_person_links and the shot ids the fan-out itself declared missing. |
| `failure` |  | Structured NodeError when the map manifest names no chunks, a chunk output is missing or still a job handle, the shot lane is empty or carries a duplicate shot index, rows disagree about the source rate, a timeRange is not OTIO, the fan-out reports a shot the lane does not contain, two windows report one shot, or the inline scene list would exceed the payload cap. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mapManifestUri` | Map Manifest URI | `text` | config |  |  | The map-items manifest listing every analyze-shot-window chunk. A manifest with zero chunks fails: shot-window-plan never emits an empty plan, so publishing one scene over the whole programme instead would be worse than failing. |
| `shots` | Shot Lane | `json` | config |  |  | The video.shots lane artifact from shot-detect. It is the authoritative source of every scene's times and of the source frame rate, which is read off the rows rather than configured — a rate stated twice is a rate that can drift, and a drifted rate shifts every scene boundary with no error. |
| `appearances` | Appearances Lane | `json` | config |  |  | The appearances.people ARTIFACT from appearance-identify, produced in this same execution. Supplies the resolved personIds a scene is correlated to BY TIME — the prompt never names anyone, so matching on names would mint a duplicate entity per spelling. There is deliberately no route that reads the lane out of durable asset state: AR-5 reserves the scope owner's segment plane to the dedicated metadata nodes. Without this the scenes are still correct and simply name nobody. |
| `namedClusters` | Named Clusters | `json` | config |  |  | face-name 1.2.0's decided clusters, INLINE — each with the provider's stable celebrity id and its real presence intervals. Joined against entityLookup to reach the Person entities collect-entities minted, which is how a recognised public figure reaches a scene with no identity-overlay artifact and no appearance-identify step. Takes precedence over the appearances artifact when both are wired: a run that produced named clusters in THIS execution knows who is on screen and when, while an artifact may be an older lane whose rows predate presence intervals. |
| `entityLookup` | Entity Lookup | `json` | config |  |  | collect-entities' lookup map, which answers external id -> entity id for the People it minted or matched. Required alongside namedClusters: without it every cluster is unresolved, and the node reports named_clusters_unresolved rather than quietly producing scenes with nobody on them. |
| `entityLookupKey` | Entity Lookup Key | `text` | config | `person` |  | Which bucket of the lookup holds the people — the collect-entities spec's own `key`. A pipeline-authoring choice, so it is configurable rather than fixed. |
| `externalIdTemplate` | External Id Template | `text` | config | `rekognition:celebrity:{celebrity_id}` |  | How a named cluster's provider id becomes the external id collect-entities keyed the Person on. Must match the pipeline's own externalIdTemplate exactly or every join misses. No {assetId} on purpose: Rekognition's celebrity id is globally stable, so one Person per public figure serves the whole library instead of one per episode. The NAME is never the key — two spellings of one actor would be two people. |
| `minOverlapSeconds` | Minimum Overlap | `number` | config | `0.5` |  | How long an appearance must overlap a scene before the person is listed on it. A face visible for three frames as someone crosses the background is not a participant, and zero would make every scene boundary a membership change. |
| `mergeWeakBoundaries` | Merge Weak Boundaries | `boolean` | config | `true` |  | Absorb a scene boundary the model declared as a change of SUBJECT when the voted setting is unchanged. Measured on one 719 s programme, this is what turns five consecutive one-shot end-card scenes (Netflix, Sony, Red, Fotokem, Dolby logos - each boundary_reason subject_change, each setting title_card) back into one, taking 17 scenes to 12 while leaving every location_change, every after_black, and a subject_change that did move place, untouched. Off removes only this rule; with mergeAtWindowEdge off and similarityMergeThreshold 0 as well, the grouping is the model's raw flags, which is how the two are compared on new material without shipping a version to find out. Where a boundary was overridden is recorded per scene in absorbedBoundaries, never silently. |
| `mergeAtWindowEdge` | Merge At Window Edges | `boolean` | config | `true` |  | Absorb a location_change on the FIRST shot of a window when that shot's own setting repeats the setting of the shot just before it. That shot is answered with the least context - one context shot crosses the seam - so the repeat there is far more often the seam than a cut. Measured on four runs of a 55-minute drama it removed no reference boundary and raised mean precision from 0.553 to 0.571. Needs the analyzer to echo required_shot_ids; without that it does not run and merge_at_window_edge says so. Everywhere off the seam a repeated label is still a cut, because two places can share one. |
| `centroids` | Shot Centroids | `json` | config |  |  | shot-detect's per-shot centroid artifact (384-d DINOv2, the same shot lane). Wired, it lets the similarity rule absorb a boundary whose two sides look like one set-up. Not wired, the grouping is exactly as without the rule. Centroids naming a shot the lane does not hold are refused: they belong to a different shot lane. |
| `similarityMergeThreshold` | Similarity Merge Threshold | `number` | config | `0.7` |  | Cosine similarity at or above which a boundary is absorbed: the best pair between the opener's first two shots and the previous scene's last similarityLookbackShots shots. 0 turns the rule off. Never applied to after_black, graphics_boundary or time_change, which are statements about the edit that a picture cannot argue against. Measured on four runs of a 55-minute drama against a 77-scene reference, with the window-edge rule on: mean F1 0.541 -> 0.571 (precision 0.553 -> 0.661, recall 0.530 -> 0.503), 8 reference cuts lost over the four runs. 0.65 scored F1 0.575 losing 9; 0.8 scored 0.560 losing 4. |
| `similarityLookbackShots` | Similarity Look-back | `number (integer)` | config | `4` |  | How many shots at the end of the previous scene an opener is compared with. 4 beat 8 at every threshold measured: a longer look-back reaches set-ups from earlier in the scene, which a genuinely new scene can also resemble. |
| `assetId` | Asset ID | `text` | config | `` |  | Carried onto the output and the journal. Not needed to assemble the scenes themselves — update-asset-metadata holds its own assetId — so an absent value fails at the step that needs it rather than failing assembly. |
| `maxUnreadWindowPercent` | Max Unread Windows | `number` | config | `10` |  | How much of the fan-out may be missing before assembly refuses, as a percent of PLANNED windows. Defaults to 10 to match the Map's failure_policy.tolerate_percent in the shipped body: the Map decides how many windows a run may lose and this decides how many the lane may be assembled without, so setting them apart means the run pays for every window and then fails here. A lost window is accounted, not hidden — its shots are named in unread_shot_ids and surface in their scene's shots_gap. Above the ceiling, assembling from a minority of answered windows would be confident nonsense. |
| `maxInlineBytes` | Max Inline Bytes | `number (integer)` | config | `0` |  | Optional operator bound on the scene record list, in bytes. 0 (the default) means no bound. This is NOT the Step Functions 256 KB state limit: the list reaches the next node through this node's output.json on S3, never through state, and the same mechanism carries multi-megabyte lists elsewhere in this pipeline. Through 1.4.0 this defaulted to 200000 citing that limit, which failed a 114-scene asset at 469025 bytes in a run where another map-items node had just resolved a 438-item list from a 2.2 MB output. Set a value only against a ceiling that exists; the real ones (prepare Lambda memory, artifact part caps) are in megabytes. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Folds the shot-window fan-out into a structure.scenes lane: groups shots on |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
