# Assign Hour Faces

`assign-hour-faces` · latest **1.0.0** · runs as `lambda`

> Assigns a live hour's faces: who is on screen and which face is evidence for each hour speaker. Writes the appearances.people lane and seals the hour's faces at close.

Who is on screen in a live hour, and which face is evidence for naming each hour speaker. The live counterpart of `assign-asset-faces`.
Three steps of one node type in `live-hour-interviews-incremental` 1.7.0, each instance
mapping the pipeline slot `faces` to the document `hour-faces` that `face-window-detect`
fills (`state_documents: {"faces": "hour-faces"}`). No step state: it would be private to
each instance.

### Steps

**`assign`** (`n_faces`, between `n_read_lower_thirds —frames→` and `n_partition`).
Passes the inbound frames data through unchanged plus `faces_assign`.

1. The tenant face switch. `off` → skipped; a failed read → `settings_unavailable`.
2. With `retire_pending` (the detector reset the document) and `persistent`:
   `POST /entities/faces/clusters/retire {scopeAssetId: hour, keepAssignmentId}` first.
   Success clears the flag; a failure skips the registry for the run (`retire_failed`)
   and retries next run, because a second share of the hour would be worse.
3. The hour's turns: the speakers step's relabelled tail (`transcript`, hour speakers
   `H{k}`) replaces the stored turns from the tail's start; `speakerMerges` are applied.
4. The co-occurrence rule (`src/cooccurrence.py`, the same code as `assign-asset-faces`)
   per hour speaker over the whole hour's sampled frames.
5. Card + face pairs (`src/cards.py`): name cards from `read-lower-thirds` (frame time
   from the filmstrip key), accumulated in the document, paired with the single dominant
   face on the same grid step while the speaker whose turn contains the time is talking,
   on 2 distinct card frames. The card's person is the hour record whose card or confirmed
   name folds equal, once materialized.
6. Under `persistent` only: identify (`POST /entities/identify`, best crop, once per face
   per crop change; 99 names, 85–99 raises a `face.match` proposal); the registry resolve
   of qualifying faces (3 usable crops, 4 s on screen; at most 30 per call) under the
   document's `assignment_id`; the face labels read; `bind via card` for pairs and
   `bind via voice` for a face that is evidence for a speaker whose voice cluster is
   bound (`globalSpeakers[H].personId`); human decisions; conflicts as
   `evidence.conflict` review items (once per face and person set); celebrity evidence
   (`src/celebrity.py`: deployment flag and `celebrityEvidence`, ≤ 15 faces per run, the
   middleware's `celebrity_vote`) that never names and only marks a face `corroborated`.
7. Writes `turns`, `speaker_faces`, `face_people`, `card_pairs` (and its working state)
   into the document, so a close run that skips this step still has them.

**`appearances`** (`n_faces_appearances`, after the turns lane). Builds the
`appearances.people` rows (`src/appearances.py`): one row per contiguous on-screen
interval of a face with at least 4 s in the hour, gaps of 4 s or less merged, fields
`label` (only without `personId`), `confidence`, `personId`, `nameSource`,
`globalFaceId`, `hourFaceId`, `faceAssignmentId`. It compares them with the lane and
rewrites from the first row that differs. Rows of different faces overlap, so only
the rows that **start** at or after that point are sent: the Asset Service keeps every
published row that starts before the replace range, and re-sending one would store it a
second time, clipped to the slice. The result is `route: write` with the items and the
slice, or `route: skip` with no items and a null slice, which the following
`update-asset-metadata` 3.1.0 step (`skipIfEmpty: true`) records as a no-op.

On-screen precedence: human, card pair (`name_card`), identify ≥ 99
(`collection_match`), cluster bound via card or reviewer (`collection_match`), cluster
bound via voice (`voice_face_match`), unnamed global face (`Face {n}`,
`machine_recurrence`), otherwise `Face F{n}` (`none`). Each face in `face_people` also
carries the finer `basis` of that decision (`human`, `card_pair`, `identify`,
`cluster_card`, `cluster_confirmed`, `cluster_voice`, `unnamed`), which the speaker
decision point reads: only `identify`, `cluster_card`, `cluster_confirmed` and `human`
may name a speaker.

**The hour's decision first**. `reconcile-live-partition` 1.6.0's decide
runs after `assign` in the same run and decides each face again on screen
(`hour.fusion.faces`): a reviewer's `HUMANDECISION#` for the face, then the card + face
pair resolved by the hour's names (which `assign` could not resolve before
`collect-entities` ran), then what `assign` decided. The `appearances` step reads that
verdict from the `hour` slot first (`appearances.on_screen`), keeping `assign`'s global
face id; a human or card verdict has confidence 1.0.

**`seal`** (`n_faces_seal`, on the close path, before `n_seal`). A final resolve of every
qualifying face (persistent), then
`DELETE /entities/faces/transient-collections/{id}`: the entities domain deletes the hour
collection and **deregisters** it from the runtime registry. A failed delete logs WARNING
and the sweeper's hour rule reaps it. Then the document is redacted to its conclusions
(`assignment_id`, `turns`, `speaker_faces`, `face_people`, `card_pairs`, `sealed: true`);
it expires with the pipeline scope's 7-day TTL.

### Leaving persistent

The cached registry view in the document (`registry`: global face id, number, bound
person), the identify answers and the celebrity votes are applied only while the run is
`persistent`. A run that is not (the tenant moved to `hour_only`, or a 409 downgraded the
run) drops all three from the document and decides every face from the hour alone (card
pair or `Face F{n}`), so after the U1 purge the hour publishes no purged global face id
and no face-derived person in `face_people` or `appearances.people`.

### Routing

Not outcome-routed: every step has the one output `output` and returns no routing key, and
the node is not in `EXCLUSIVE_OUTPUTS`. A router at `n_faces` would sit inside
`read_lower_thirds`' fan-out (`faces`, `names`, `decide`), which the sequential compiler can
serialize only when no node in it routes (`domain/sequential_plan.py`; the pipeline is
refused with PIPE_032 otherwise, which the person-faces dry run found). The
`appearances` step's skip is therefore an empty item list.

### Failures

Identify or registry 5xx, 429 or timeout marks the face `degraded` (no write, no
proposal), and the next run retries. An identify 4xx (422 `FACE_CROP_UNUSABLE`: the padded
crop holds no face, or two in a two-shot) is final for that crop: the step tries the face's
next usable crop, and when all are refused it records a scoreless answer for that crop
revision, so the face is not identified again until its crops change and still goes on to
the registry resolve; 409 `FACES_NOT_PERSISTENT` downgrades the run to `hour_only`
behaviour; 503 `FACE_CLUSTER_BUSY` is retried 3 times with backoff. None of these fails
the window run.

### Versions

- **1.0.3**: the seal step's final resolve goes out in batches of at most five resolving
  faces, one request after another inside a 180 s budget. Thirty faces in one request ran
  past the entities API's 35 s limit (HTTP 504) on a test deployment. A failed batch is logged and
  the others still resolve; `faces_seal.resolve_batches` reports total, failed and skipped.
- **1.0.2**: a name card's person is also resolved through an hour speaker named by voice
  match (the map is read by the card's own name). 1.0.1 took only own-turn cards and
  confirmations, so a returning guest the hour recognised by voice was never card-enrolled.
- **1.0.1**: the same calls, made concurrently. Identify and the `face.match` proposals run
  on a pool and are applied in face order; celebrity evidence and the human decisions read
  run in the background, off the resolve, labels and bind path. RecognizeCelebrities is asked
  once per crop (the matches stay in the hour document as `celebrity_crops` until the seal)
  instead of again for every best crop whenever one changed. On a test deployment, 1.0.0's assign step
  took 4.5 s p50 and 11.6 s p95 per window run.
- **1.0.0**: first version. Phase 3 (amended before its first deploy): the face
  `basis` and the hour's on-screen decision, above.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | assign: read-lower-thirds' frames output; appearances: the turns lane step (or the turns step's skip); seal: the validate step's report or the acknowledge step's close. Passed through. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | Every step: the input data passed through, plus faces_assign (assign), the appearances rows and slice (appearances: step, route, reason, items, rows, slice_start_seconds, slice_end_seconds) or faces_seal (seal). No routing key. |
| `failure` |  | A configuration error or a pipeline state failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `step` | Step | `select` | config | `assign` |  | assign, appearances or seal. One output for every step; the node is not outcome-routed. |
| `hourAssetId` | Hour Asset ID | `text` | config | `` |  | The derived hour asset. |
| `sourceAssetId` | Source Asset ID | `text` | config | `` |  | The live source the hour was cut from (the registry's source asset). |
| `transcript` | Transcript | `json` | config |  |  | assign: the speakers step's tail cues relabelled to hour speakers; null on a run where the speaker steps did not run (the document's turns are used). |
| `speakerMap` | Speaker Map | `json` | config |  |  | assign: the speakers step's local -> hour speaker map (reported; the transcript is already relabelled). |
| `speakerMerges` | Speaker Merges | `json` | config |  |  | assign: hour speakers merged this run, {from, into}; applied to the stored turns. |
| `globalSpeakers` | Global Speakers | `json` | config |  |  | assign: {H: {globalSpeakerId, number, personId}}; a bound voice cluster binds the speaker's evidence face via voice. |
| `celebrityEvidence` | Celebrity Evidence | `boolean` | config | `true` |  | assign: run RecognizeCelebrities on uncarded faces as evidence only (also needs the deployment's celebrity flag). |
| `policyRef` | Policy | `text` | config | `live-hour-interviews` |  | The authorizing policy recorded on unattended face writes (faces/{policyRef}@v1). |
| `headMs` | Head (ms) | `number` | config |  |  | appearances: rows end at the transcript head (and never past the faces coverage). |
| `closeHeadMs` | Close Head (ms) | `number` | config |  |  | appearances: the head on a close run. |
| `shadow` | Shadow | `boolean` | config | `false` |  | appearances: write nothing (shadow mode). |
| `intervalSeconds` | Frame Interval (seconds) | `number` | config | `2` |  | The filmstrip's grid. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Assigns a live hour's faces: who is on screen and which face is evidence |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
