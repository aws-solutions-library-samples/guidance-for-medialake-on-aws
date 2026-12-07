# Assign Asset Faces

`assign-asset-faces` · latest **1.0.0** · runs as `lambda`

> Assigns a VoD asset's faces through the tenant face-cluster registry: who is on screen, and face evidence for naming its speakers. Uncertain results become review items.

The VoD counterpart of `assign-hour-faces`. It runs after
`face-cluster` 1.2.0 and `face-name` 1.4.0 in
[News Person Faces](../../templates/resources/pipelines/news-person-faces-pipeline/README.md)
and writes no lane itself: its `segments` artifact is written to `appearances.people` by
`update-asset-metadata`.

### 1.0.0

1. **The tenant face switch** (`GET /entities/settings/faces`). `off` (only when the tenant explicitly set it; an unset tenant is `persistent`): an empty artifact,
   `status: skipped, reason: faces_off`. A failed read: `face-name`'s rows passed through
   with any celebrity label removed, `reason: settings_unavailable`.
2. **What the routed run committed.** The `editorial.interviews` lane's `participants`
   (`speaker_id`, `name`, `name_on_screen`, `name_on_screen_origin`), the asset's
   `has-participant` and `contains-interview` relations, and the transcript turns. A lane
   row without `participants` (routed 4.6.0 or earlier) gives no card pairs
   (`reason: lane_without_cards`).
3. **The co-occurrence rule** (`src/cooccurrence.py`): a face is evidence for a speaker
   when it is the dominant face (the only face, or 1.5 times the next box) in more than
   half of the speaker's counting turns (2 or more sampled frames, the first and last
   second ignored), in at least 2 of them, and appears in at most 5 % of the other
   speakers' frames. If two faces qualify, neither does. A face's box area is its median
   best-frame area, because `face-track` keeps boxes for its best frames only.
4. **Card + face pairs** (`src/cards.py`): an own-turn card read at turn start +
   `cardOffsetsSeconds` (the routed pipeline's `[3, 7, 12]`) pairs with the single dominant
   face of the nearest frame within 1 s, on at least 2 card times.
5. **Under `persistent`**: the faces assignment id `sha256(assetId:executionId)[:24]` (a
   retry in one execution sends the same id; a re-run a new one); `retire` before the
   first resolve (always, even when the run found no face), so a re-run replaces the previous run's share (a failed retire skips the
   registry for the run, `reason: retire_failed`); identify per face with 3 usable crops
   (99 or more names the face, 85 to 99 raises `face.match`); the registry resolve, only for
   faces with 3 usable crops and none an entities failure marked degraded;
   `bind` via card for every card pair whose person is known. Crops are published to
   `tenants/{tenant}/faces/candidates/{run}/…` in the Derived bucket. `hour_only` calls
   none of these.
6. **Appearance rows** in the on-screen order: a reviewer's decision (`human`), a card pair
   (`name_card`), identify at 99 (`collection_match`), a cluster bound via card or a
   reviewer (`collection_match`), a cluster bound via a voice (`voice_face_match`), an
   unnamed global face (`Face {n}`, `machine_recurrence`), a scope-only face (`Face F{n}`,
   `none`). Each row carries `hourFaceId`, `faceAssignmentId` and, under `persistent`,
   `globalFaceId`. Two sources naming different persons for one face raise an
   `evidence.conflict` item. A celebrity vote never names anyone; it marks a face
   `corroborated` when it folds equal to a card or spoken name of the asset.
7. **Speaker evidence**, for each speaker a face is evidence for, when the face names a
   person by a reviewer, identify at 99 or a card- or reviewer-bound cluster: no person on
   the speaker → a `has-participant` link from the interview to that person
   (`evidenceModality: face`, `nameSource: face_match`, through `POST /entities/batch`);
   the speaker's person came from a spoken name and differs → a `name.variant` item; it
   came from a card and differs → an `evidence.conflict` item (one per routed person the face
   disagrees with); it agrees → nothing is
   written, `agrees: true` in `speaker_evidence`. A reviewer's decision for the speaker
   (under `sha256(assetId:diarizationVersion)[:24]`) stops the face from proposing.

Every 409 `FACES_*` is a skip, also mid-run (the tenant changed the switch): nothing more is
written and the lane artifact is empty; an Entity Service failure marks the face `degraded` and the
run continues.

### 1.0.1

- The `appearances.people` rows are written as a `segments` artifact. 1.0.0 named the stage
  `appearances`, which the artifact writer refuses, so every run failed on its last write
  and no lane was written.
- A crop is usable on box height (at least 80 px) and yaw (at most 35°) only, as
  `face-window-detect` 1.0.1 cuts live crops. The DetectFaces sharpness of a sampled proxy
  frame peaked near 26 on News Test Content assets, under the registry's floor of 40, so
  1.0.0 identified and resolved no face. A crop's quality carries no sharpness, and the
  registry treats it as unmeasured.

### 1.0.2

- The face-cluster registry is asked in calls of at most 5 resolving faces, and at most
  200 faces per call, each call carrying only its own faces' co-occurring pairs. 1.0.1 sent
  the whole asset in one call; with 30 resolving faces the call ran past the API's 29 s
  limit (504), and an asset with more than 200 faces was refused, so all of those assets'
  faces were marked `degraded` and none got a global face id. Every face is still sent
  once, under the same assignment.

### 1.0.3

- A face the registry answers `deferred` with `mint_budget` is sent again, up to 3 more
  times with a growing pause (3 s, 6 s, 9 s). The registry mints under a tenant-wide lease
  with a 10 s budget and defers the rest to the next run; a VoD asset has no next run, so
  with five assets resolving at once one asset's three card-named guests were never bound
  or enrolled. Nothing is written for a deferred face, so sending it again is safe.
- Card-named faces are sent first, then the rest longest on screen first, so a busy call
  defers the faces a card cannot bind.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `appearances` |  | face-name's output: the appearance artifact reference (one row per cluster, timeRange and presence intervals, celebrity vote as evidence) and the asset id. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `segments` |  | segments is the appearances.people rows artifact for update-asset-metadata's itemsSourceUri (grain segments). Each row carries personId when the on-screen precedence named someone, nameSource, hourFaceId, faceAssignmentId and, under persistent, globalFaceId. Also reports status (done \| skipped), reason, mode, face_assignment_id, speaker_assignment_id, faces (the registry's answer per face, with corroborated), card_pairs, cooccurrence (the rule's result per speaker), speaker_evidence (per speaker: the face, its person, its basis and the outcome: agrees, linked, not_persistent (an interview link held back under hour_only), no_interview, human_decided, conflict or name_variant), participants_linked, proposal_ids, degraded and calls. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | The VoD asset. Falls back to the asset id on face-name's output. |
| `clustersArtifact` | Clusters Artifact | `json` | config |  |  | face-cluster's clusters artifact reference (frame_intervals and best frames per cluster). |
| `appearancesArtifact` | Appearances Artifact | `json` | config |  |  | face-name's appearance artifact reference; falls back to the upstream output. |
| `framesArtifact` | Frames Artifact | `json` | config |  |  | face-plan's frames artifact reference (frame index, key and timestamp). |
| `transcript` | Transcript | `json` | config |  |  | load-output's transcript: the turns (segments with a start time and a speaker) the co-occurrence rule and the card times read. |
| `diarizationVersion` | Diarization Version | `text` | config |  |  | The version of the asset's diarization the transcript came from; the speaker numbering of human decisions is keyed by it. |
| `interviewLane` | Interview Lane | `text` | config | `editorial.interviews` |  | The lane whose rows carry the interview participants and their card fields. |
| `cardOffsetsSeconds` | Card Offsets (s) | `json` | config | `[3, 7, 12]` |  | The seconds after a turn start at which the routed pipeline's extract-lower-third-frames sampled a card. Keep equal to that node's offsetsSeconds. |
| `framesBucket` | Frames Bucket | `text` | config |  |  | Bucket of the extracted frames; defaults to the pipeline data bucket. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Assigns a VoD asset's faces through the tenant face-cluster registry: who |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
