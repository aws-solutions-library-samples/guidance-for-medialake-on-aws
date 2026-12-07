# Live Hour Interviews Incremental

Analyses a live hour's interviews window by window, as the hour is transcribed, instead of
once when the hour ends. The hour's progress lives in the pipeline's state (`settings.state`),
grouped by the derived hour asset, with one run per hour at a time (`singleFlight`).

**When it runs.** `window_commit` starts on every `AssetMetadataUpdated` of the
`audio.transcript` segment lane (one per transcribed window), and `hour_complete` on the
hour's `AssetMediaTimelineChanged` to `complete`. A Re-run or manual start of an hour runs
the same chain.

**One run.**

1. `classify` ([Live Hour Advance Prepare](../../../nodes/live-hour-advance-prepare/README.md))
   ends the run when the asset is not a derived live hour, the hour is final, or the window
   brought nothing new. Windows commit concurrently, so a run analyses only up to the end
   of the gap-free committed stretch: a window that commits before the one behind it waits
   for that one's run, and window labels never shift. On the hour's first window it adds the hour to the open-hours index
   and creates its `hour` state document.
2. `coverage` waits for the hour's last transcript only on the hour's completion
   (`live_hour_max_wait_seconds`); a window commit passes straight through.
3. `prepare` cuts the newly transcribed stretch and the unsettled tail before it, and builds
   the partition request: cues with ids, the settled segments as fixed facts, and the
   names already found for each speaker.
4. The frames of the new stretch only are read for name cards (at most
   `live_lower_third_frames_per_window` a window, `live_lower_third_max_frames_per_run` a run),
   from the hour's filmstrip.
5. The tail is partitioned with
   [Dialogue Interview Extraction (Live)](../../prompts/dialogue-interview-extraction-live-prompt/README.md),
   checked by `partition_guard` (a placeholder is retried at
   `live_partition_retry_reasoning_effort`, default `high`), snapped to the cues, and joined
   with the name cards read so far in the hour.
6. `decide` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md),
   mode `shadow`) folds the tail into the hour's state: settled segments stay fixed, and a
   segment settles once the next one has held for two runs.
7. On the hour's completion every open segment settles, `ack` commits the hour final, and
   `validate` ([Validate Hour](../../../nodes/validate-hour/README.md), `reference: lane`)
   waits up to 780 s for the whole-hour pipeline to commit its interview lane
   (`lower_third_interview_lane`), compares the hour with it, and records the diff in the
   hour's state and in a `validate-hour.json` report. No extra model call is made.

**Shadow mode.** 1.0.0 writes no entity and no lane. The whole-hour pipeline,
[News Interview Lower-Third Live](../news-interview-lower-third-live-pipeline/README.md),
stays installed beside it and remains the source of the hour's interviews; the diff is what
the shadow phase measures (interview count within 1, overlap at least 0.9, starts within
30 s). The `hour` document is inspectable in the pipeline's State tab.

Installed by the `live-source-interviews` package (1.2.0). Variables it shares with the hour
pipeline (the model, the coverage wait, the frame selection, the partition retries and the
interview lane) are
declared the same way, so one answer drives both.

## 1.1.0 — hour speakers and stored voiceprints (shadow, phase 2)

Between `prepare` and the frames, [Assign Hour Speakers](../../../nodes/assign-hour-speakers/README.md)
gives every voice one id across the hour's windows, as the tenant's voiceprint switch allows
(`live_hour_speaker_mode`, default `auto`):

1. `speakers_plan` reads the switch (`GET /entities/settings/voiceprints`). `off` runs
   `model_hint`; `hour_only` and `persistent` run `voiceprint`. With new speech in
   `voiceprint` mode the run stages the new stretch's audio as 16 kHz WAV, cut to the
   stretch (`voice_stage`, [Stage Media Range](../../../nodes/stage-media-range/README.md)
   2.1.0), and voiceprints its cues (`voice_submit`, `voice_wait`, `voice`).
2. `speakers` assigns hour speakers (centroids in its step state, sensitive, 2 days) or, in
   `model_hint`, relabels the windows the hour already joined and gives the prompt the hour
   speakers' names and recent lines. The partition, the guard, the cue snapping, the frame
   selection and the name binding all read its relabelled transcript, rows and readings.
3. With the switch `persistent`, `voice_match` matches untagged speakers that have three clean
   voiceprints against the voiceprints stored from earlier hours, voting per person.
4. `entities` resolves the named participants without creating anyone
   ([Collect Entities](../../../nodes/collect-entities/README.md), `resolveOnly`), and
   `decide` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
   1.1.0) binds card-named speakers to their person, tags a speaker by voice only under every
   safeguard (the rest are proposals in the `hour` document), and selects up to three
   voiceprints of each newly card-bound speaker.
5. `voice_store` writes the selected voiceprints to the speaker index, `materialize` binds
   them to the person as voice evidence (materialize-entity-graph 1.5.0, the batch by
   reference), and `ack` deletes any it could not bind.

Still shadow: no interview, link or lane is written. The voice evidence binds only people
who already exist; a person the hour pipeline creates at the hour's end is stored in a later
hour.


## 1.2.0 — live entities and the finalize backstop (phase 3)

The reconcile step runs in mode `decide`: an interview is created when
it settles, `final`, with its links written once and closed (`contains-interview` from the
hour, `has-participant` from the interview and the hour, `features-organization`,
`about-topic`, `mentions`). `collect-entities` resolves, or creates within the hour by mint
key, the people, organizations, topics and places the tail names, before the reconcile step
reads them. The hour's interview lane (`lower_third_interview_lane`) is rewritten by range
(`update-asset-metadata` 3.1.0 slice write) for what each run changed: an open interview is
a `status: live` row, a settled one `final` with its `interviewEntityId`. The lane is
written right after the decision and before the entity writes, because the workflow can
only hand the lane step its rows from the step directly before it; the row's entity id is
derived from the mint key, so it names the entity the same run creates moments later.

**Finalize backstop.** `finalize_sweep` (`schedule-trigger`, `cron(20 * * * ? *)`,
groupless) runs classify's sweep; `requeue-self` starts one run per stale hour, which is a
normal finalize under single flight. A stalled hour quiet for
`live_hour_stall_close_seconds`, a third failed finalize and a silent hour route `close`:
the reconcile step settles the open interviews without a model and the acknowledgement
commits the hour `final`. A finalize validates (`validate-hour`, the medoid of three whole-hour
partitions with `dialogue-interview-extraction-prompt`, report only) and seals the hour's filmstrip; a
close that is not a stall seals only; a stalled close does neither (its timeline is still
open). The pipelines service stack alarms on `LiveHourFinalizeRedriven`,
`LiveHourFinalizeForceClosed` and `LiveHourFinalizeAbandoned`.

`live_hour_shadow` (default false) turns the reconcile step into shadow and the entity
step into resolve-only together: nothing but voice evidence is written. The whole-hour
pipeline is no longer a dependency (`live-source-interviews` 2.0.0).

## 1.7.9 — the spelling-review note stays out of the Bio (fix)

`n_collect_entities` keeps the extraction's spelling-review note in `nameReviewNote`, not in
`description`, for a speaker or a mentioned person whose spelling the model normalised. In
1.7.8 the note showed as the person's Bio, and because a mention-only person is shared
across assets by name, it showed on VoD assets too. The VoD pipelines have kept it in
`nameReviewNote` since `news-interview-lower-third-routed-pipeline` 4.1.0. Everything else
is 1.7.8's.

## 1.7.6 — a voice-recognised guest's name card enrolls his face (fix)

The three `assign-hour-faces` steps run 1.0.2, which resolves a name card's person through
an hour speaker named by voice match as well as by an own-turn card or a confirmation. In
1.7.5 a returning guest whose voice the hour recognised was never card-enrolled again.
Everything else is 1.7.5's.

## 1.7.5 — the faces steps make their calls concurrently (fix)

`n_faces_detect` runs `face-window-detect` 1.0.4 and the three `assign-hour-faces` steps run
1.0.1. Both make 1.7.4's calls concurrently instead of one after another; on a test deployment 1.7.4's
faces steps added 15.8 s p50 and 22.8 s p95 per window run against 15 s. Everything else is
1.7.4's.

## 1.7.4 — a shot cut ends a face track (fix)

`n_faces_detect` runs `face-window-detect` 1.0.3, which ends a track at a shot cut (the
padded face region's dhash). 1.7.3 tracked on box overlap alone, so in a fixed news inset
the guest after a cut joined the previous speaker's track, and a name card could enroll a
person with someone else's face. Everything else is 1.7.3's.

## 1.7.3 — face crop size and count are variables (fix)

`n_faces_detect` runs `face-window-detect` 1.0.2 with `minBoxHeightPx:
${face_min_box_height_px}` (default 120, 80 to 1080) and `cropsPerTrack:
${face_crops_per_track}` (default 2, 1 to 3). 1.7.2 cut, indexed and searched 3 crops of
every track at least 80 px tall; on a test deployment's multi-panel news layout that was 130–165 hour
faces an hour and $1.07–1.33 per source-hour against the $0.80 ceiling. Smaller faces are
still tracked and shown on `appearances.people`. A face needs 3 usable crops before it is
identified or resolved, so at 2 crops per track it needs two tracks. Everything else is
1.7.2's.

## 1.7.2 — the decision point reads its labels again (fix)

`n_decide`, `n_ack` and `n_story_ack` run reconcile-live-partition 1.6.1, which reads voice
labels 25 persons per request. 1.6.0's 50-id query string was refused by the API's WAF, so
face and voice evidence never reached speaker naming on a busy hour. Everything else is
1.7.1's.

## 1.7.1 — face crops are cut (fix)

`n_faces_detect` runs face-window-detect 1.0.1, which cuts face crops on box height and yaw
only. 1.0.0's sharpness floor was read from a 30-frame grid cell, which no real broadcast
face passes, so no hour face was clustered, identified or resolved. Everything else is
1.7.0's.

## 1.7.0 — live faces (person-faces Phase 2)

Faces become another way to track people in a live hour. New steps, each mapping the pipeline
slot `faces` to the document `hour-faces` (`state_documents: {"faces": "hour-faces"}`):

```
n_prepare —go→ n_faces_detect —output→ n_speakers_plan          (face-window-detect 1.0.0)
n_read_lower_thirds —frames→ n_faces —output→ n_partition       (assign-hour-faces, assign)
n_turns —write→ n_turns_lane —metadata_updated→ n_faces_appearances
n_turns —skip→  n_faces_appearances                              (assign-hour-faces, appearances)
n_faces_appearances —output→ n_appearances_lane —metadata_updated→ n_ack
                                    (skipIfEmpty: an unchanged range writes nothing)
n_validate —report→ n_faces_seal —output→ n_seal                 (assign-hour-faces, seal)
n_ack —closed→ n_faces_seal
```

- `n_faces_detect` runs every window run: the tenant face switch, the hour's transient
  collection (opened and registered for teardown by the entities domain,
  `{prefix}-{env}-ft-hour-{tenant_hash8}-{k}`), a contiguous-frame cursor over the hour's
  1280 px `faces` frames (`live-source-filmstrip-pipeline` 1.1.0), grid `DetectFaces`, IoU
  tracking and hour clustering into `F{n}`. It passes prepare's data through.
- `n_faces` decides who is on screen and which face is evidence for each hour speaker (the
  co-occurrence rule), pairs name cards with faces, and under `persistent` resolves faces to
  tenant-wide face clusters, binds them via card or a bound voice and raises review items.
  It passes the frames data through to `n_partition`.
- `n_faces_appearances` writes the hour's `appearances.people` lane by range through
  `n_appearances_lane` (`update-asset-metadata` 3.1.0, `skipIfEmpty: true`). It is not a
  router: a router inside `read_lower_thirds`' fan-out would make the pipeline
  uncompilable (PIPE_032), so the face steps have one output each and an unchanged range
  is an empty item list.
- `n_faces_seal` (close path) resolves once more, deletes and deregisters the hour
  collection, and redacts the document to its conclusions. A missed seal is reaped by the
  entities sweeper's hour rule (an open hour collection idle for 6 h).
- `n_entities` moves from `collect-entities` 1.3.0 to 1.4.0 (one entity per type and name per
  run, and 1.3.1's `POST /entities/batch` write path); the speaker steps move to
  `assign-hour-speakers` 1.2.0 (the face name sources); `n_validate` to `validate-hour` 1.1.0
  (face checks, reading `hour-faces`); `n_seal` to `append-window-filmstrip` 1.1.0, so
  `frames.faces` is never registered.
- New variables: `face_celebrity_evidence` (default true, evidence only) and
  `face_pipeline_policy_ref` (default `live-hour-interviews`).
- Fusion (person-faces Phase 3, amended before 1.7.0's first deploy): `n_decide`, `n_ack`
  and `n_story_ack` run `reconcile-live-partition` 1.6.0 and map the `faces` slot to
  `hour-faces`. `n_decide` takes `speakerFaces` and `facePeople` from `n_faces`
  (`{{nodes.faces.output.faces_assign.* ?? null}}`; null on the close paths, where the node
  reads the `hour-faces` document), `speakerAssignmentId` from `n_speakers` and `policyRef`
  from `face_pipeline_policy_ref`. Its one precedence (human, card, voice and face agreeing,
  voice cluster, face, voice tag, spoken name) names the speakers' turns, the interview
  participants and the appearance rows, raises disagreements as `evidence.conflict` items
  and sends card-and-biometric agreements for the automatic merge of name variants. No
  state, edge or Task is added for it (the calls are inside `n_decide`).
- No `Wait`, poll or self-trigger state is added; every router outcome keeps one target.
  Five Task states (100 top-level states against 1.6.6's 90); +4 transitions per window
  run and +3 per close run.

## 1.3.0 — failure injection (phase 4)

`live_hour_fault_injection` (default `[]`, validation only) is wired into classify,
prepare, decide and the apply step. Each entry is `{"point": …, "hourAssetId": …,
"times": N}` and disturbs only the derived hour asset it names (`sourceAssetId` instead
of `hourAssetId` disturbs every hour of that live source; `fail_action` needs the hour):

| Point | Step | What happens |
|---|---|---|
| `drop_hour_complete` | classify | the hour's completion event is dropped; the hourly sweep re-drives the hour through `requeue-self`, which finalizes it |
| `kill_after_index` | classify | the run fails after the `open-hours` index write, before the `hour` create |
| `kill_after_readings` | decide | the run fails after the `readings` write, before the `hour` commit |
| `kill_after_decide` | decide | the run fails after the `hour` commit, before the actions are applied and acknowledged |
| `fail_finalize` | prepare | every finalize of the hour fails; the fourth start closes it with `closedReason: finalize_failed` |
| `fail_action` | apply | the hour's actions of `kinds` (or with ids in `actionIds`) are refused with a 400 and dead-lettered after three attempts |

A kill fires `times` times for the hour (default 1, at most 10), counted in the hour's
`faults` state document, and the next run recovers. An unknown point fails the run. How
to run each case on a deployment is in the runbook
`openwiki/runbooks/runbook-live-hour-failure-injection.md`. Leave the variable empty in
production.

## 1.4.0 — interview summaries

A live interview's description was its one-line boundary reason. Now, when an interview
becomes final, `decide` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
1.4.0) adds a `summarize_interview` action after its links, and the new step `summarize`
([Summarize Live Interview](../../../nodes/summarize-live-interview/README.md) 1.0.0), between
`voice_store` and `materialize`, calls
[Interview Summary (Live)](../../prompts/interview-summary-live-prompt/README.md) once per
interview with its transcript (ad breaks cut out), on `lower_third_model_id` at medium
reasoning effort, retrying a placeholder answer once at high. It writes the description of
two to four sentences into the interview's upsert or close, so the interview is created with
it and its "Created by" credits the summary prompt and model. `materialize`
([Materialize Entity Graph](../../../nodes/materialize-entity-graph/README.md) 1.7.0) then
writes the interview's block and one sentence on each named participant's person page,
never over a person's own edit (a user's or an agent's).

One model call per interview, when it ends, never while it runs; a replay reuses the cached
summary. A summary never fails the run: no transcript, a model error or an answer still
rejected keeps the one-line description with `summaryStatus: skipped` and the reason. A
model-free close records `summaryStatus: not_run`. `live_interview_summaries` (default
`true`) set to `false` keeps 1.3.0's behaviour.

## 1.4.1 — the interview summary is not cached

`summarize` runs [Summarize Live Interview](../../../nodes/summarize-live-interview/README.md)
1.0.1, which goes with [Interview Summary (Live)](../../prompts/interview-summary-live-prompt/README.md)
1.0.1: prompt caching is off on the summary prompt. Each summary is one call per interview
and no call read the cached prefix back, so every summary paid the cache-write rate on its
whole input. Every other step, prompt and variable is 1.4.0's.

## 1.6.1 — the story summary cache is pruned (fix)

`summarize` and `story_summarize` run [Summarize Live Interview](../../../nodes/summarize-live-interview/README.md)
1.1.1, which keeps only each story's newest cached summary in the source group's
`summaries` document and drops a final story's 30 minutes after it was written; 1.1.0 kept
every story state for as long as the source ran. Every other step, setting and variable is
1.6.0's.

## 1.6.0 — live stories and the guest start

Live. A live source's interviews, and its monologues of 20 s or more, are
grouped into **stories** that carry across hours. Steps on the newer node versions:
`classify`/`prepare` ([Live Hour Advance Prepare](../../../nodes/live-hour-advance-prepare/README.md)
1.3.0), `decide`/`ack` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
1.5.0), `summarize` ([Summarize Live Interview](../../../nodes/summarize-live-interview/README.md)
1.1.0) and `materialize` ([Materialize Entity Graph](../../../nodes/materialize-entity-graph/README.md)
1.8.0).

- **The claim.** `prepare` hands the partition the source's open stories (`open_stories`
  slot of [Dialogue Interview Extraction (Live)](../../prompts/dialogue-interview-extraction-live-prompt/README.md)
  3.0.0), and the answer claims, per segment, whether it continues an open story, starts a
  new one or belongs to none, with its evidence and key people, organizations and places.
  `entities` resolves those names (`storyPerson`, `storyOrganization`, `storyLocation`).
- **The check.** `decide` accepts a continuation only when the segment shares a key entity
  with the story and starts within `live_story_max_gap_seconds` (default 1200) of one of
  its parts. Otherwise the segment starts a story of its own and a `possibly-same-story`
  proposal is written for review. Code never merges stories.
- **The writes.** Each story is a `story` entity (`entity.story`: name, summary, start and
  end, `analysisStatus` live or final, its hours and source), linked from its parts
  (`part-of-story`, each with its own start and end), to its key entities
  (`has-key-entity`) and from each hour (`contains-story`); a monologue part is a
  `monologue` entity (`contains-monologue` from its hour). The new `story_lane` step writes
  the hour's `editorial.stories` lane, one band per story with its parts, after the
  interview lane and before `voice_store`. Open stories are kept in the source's `stories`
  state document (group = the source asset id) with their own outbox, and the
  `open-story-sources` index lets the hourly sweep find them.
- **Summaries.** `summarize` writes each story's summary with
  [Story Summary (Live)](../../prompts/story-summary-live-prompt/README.md) when it gains
  parts and when it goes final (no prompt caching), and searches the tenant's stories for
  `possibly-same-story` proposals (another source, or the same source after an idle close).
  `live_story_summaries` false turns both off.
- **Going final.** A story goes final `live_story_idle_seconds` (default 1800) after its
  last part in the source's settled media time. When no hour of the source is open, the
  hourly sweep re-drives the source and `classify` routes its new `stories` output to
  `decide` (`storiesClose`), which closes the stories idle in wall time and routes
  `stories` to its own chain: `story_summarize` → `story_materialize` (`assetId: null`) →
  `story_ack` (`storiesClose: true`, routes `done`, nothing wired). The chain never reaches
  `turns`, which needs an hour asset.
- **Guest start.** `decide` reads the transcript
  (`{{nodes.speakers.output.transcript ?? null}}`; the close and stories routes skip
  `speakers`) and records each interview's `guestStartTime`, the first cue of a `side:
  guest` participant at least 2 s after its start and outside its ad breaks, on the
  interview and its `contains-interview` link.

`story_lane` takes `decide`'s output as its primary input through a data edge on
`decide`'s `done` output, which `decide` (mode `decide`) never routes: an
`update-asset-metadata` step reads `itemsSourcePath` only from its primary input, and
`decide`'s `live` output already leads to `lane`. The edge adds no route; `lane` →
`story_lane` orders the two lane writes.

New variables: `live_stories` (default `true`; false assigns nothing new, open stories
still close), `live_story_max_gap_seconds`, `live_story_idle_seconds` and
`live_story_summaries` (default `true`). Every other step, setting and variable is 1.5.2's.

## 1.5.2 — `ack` settings resolve (fix)

1.5.1 failed every run at `ack`: its `applied` and `failed` settings read
`{{nodes.materialize.output.applied ?? []}}`, and `[]` is not a supported reference default
(a default is a string, number, `true`, `false` or `null`). The reference never resolved and
`ack` refused the literal template. 1.5.2 uses `?? null`; a null setting falls back to the
step's input, as in 1.4.2. Every other step, setting and variable is 1.5.1's.

## 1.5.1 — `ack` after `turns` (fix)

1.5.0 could not be installed: `materialize` led to both `ack` and `turns`, and `turns` is a
router (`write` or `skip`), so the pipeline had two parallel steps that each reach a branch
and validation refused it (`PIPE_032`). In 1.5.1 `materialize` leads only to `turns`, and
`ack` runs after `turns_lane` or after `turns` routes `skip`. `ack` reads the applied and
failed action ids from `materialize`'s output through its `applied` and `failed` settings
instead of its direct input. Every other step, setting and variable is 1.5.0's.

## 1.5.0 — speaker labels and global speakers (decision D17–)

The hour asset gets an `audio.speaker-turns` lane, so the transcript reader can show who
is speaking. After `materialize`, the new step `turns`
([Assign Hour Speakers](../../../nodes/assign-hour-speakers/README.md) 1.1.0, step `turns`)
builds one row per speaker turn of the hour so far from the transcript, the hour document,
the `speakers` step's output and the lane itself. A raw window-scoped label (`w03_spk_1`)
never reaches the lane. Each row carries `speaker` and, when known, `personId`, a spoken or
not-yet-resolved name in `speakerName` (`nameSource: transcript_inference` for a spoken
one, never with a `personId`), `nameSource`, and under the switch `persistent`
`globalSpeakerId` and `speakerAssignmentId`. `turns_lane`
([Update Asset Metadata](../../../nodes/update-asset-metadata/README.md) 3.1.0) writes only
the slice from the first turn whose label changed, so a merge, a new name card or a new
binding in a later window rewrites the earlier turns of that speaker and no other number
shifts. `turns` routes `skip` when nothing changed, on a shadow install
(`live_hour_shadow`), or when the entities check fails (`entity_check_degraded`; the next
run retries). On the close route it recomputes only the names of the existing rows.

`ack` now waits for `turns` (and for `turns_lane` when it writes); `materialize` stays its
primary input. `audio.transcript`, the pipeline's own trigger, is never written, and no
shipped pipeline triggers on `audio.speaker-turns`, so the turns write cannot start a run.

Under the tenant voiceprint switch `persistent`, `speakers` (with
`policyRef: live-hour-interviews` and the live source's id) resolves the hour's speakers
against the tenant voice registry, so one voice heard in many hours or on many sources
carries one global speaker id, and `turns` binds a resolved speaker's voice cluster to the
person its name card names. A person bound today names every earlier turn of that voice
through the labels read; the lanes of earlier hours are not rewritten.

## 1.8.0 — the window run in parallel, the close off the critical path (feature)

- `settings.parallelBranches: true`: after `prepare —go→ pending`, the run is
  `Wave_0` (faces_detect | the voiceprint chain → speakers | extract_frames → map_read →
  read_lower_thirds | summarize → materialize), `Wave_1` (relabel | the partition chain |
  voice_match | faces), names → entities → decide, then `lane` and `Wave_2` (story_lane |
  voice_store | turns → turns_lane | faces_appearances → appearances_lane) joined at `ack`.
- `n_pending` (reconcile-live-partition 1.7.0, `mode: pending`) claims the previous run's
  actions; `summarize` and `materialize` apply them in `Wave_0`, `ack` acknowledges them.
  An interview's entity appears about one window later than in 1.7.9. `ack`
  (`deferFinal: true`) routes `apply` to the story trio while a finalizing hour still has
  unapplied actions; that trio's ack commits final. `decide`'s `skip` also reaches the
  tail, so a covered run still acknowledges what it applied.
- `ack` and `story_ack` route `finalized` and `closed` to the filmstrip seal. The faces
  seal and validate-hour run in the post-close run the hourly sweep starts:
  `classify —post_close→ faces_seal → post_ack —finalized→ validate`.
- `settings.state.coalesce: {eventTypes: [AssetMetadataUpdated]}`: a group keeps one
  waiting window start and publishes no `single_flight_expired` rejection.
- Node versions: analyze-image 1.3.0 and read-lower-thirds 1.2.0 (Low reasoning effort),
  assign-hour-speakers 1.3.0 (new `n_relabel`), merge-onscreen-names 1.6.0 (the verbatim
  card reading is a person alias), reconcile-live-partition 1.7.0, summarize-live-interview
  1.2.0, live-hour-advance-prepare 1.4.0.


## 1.8.1 — the story lane and voice store read the decision again (fix)

1.8.0 started `Wave_2` from `lane`, an [Update Asset Metadata](../../../nodes/update-asset-metadata/README.md)
3.1.0 step whose output is its own write result. `story_lane` (`itemsSourcePath:
story_lane_items`) and `voice_store` (the decision's `vectors`) read `inputs.data` from
their first input source, `lane`, so on a test deployment `story_lane` failed every window run and
`voice_store` stored no voiceprints. In 1.7.9 both had `decide` as a direct source. 1.8.1
runs `lane` on update-asset-metadata 3.2.0 with `passThroughInput: true`, so its output is
the decision's data with the interview lane write result laid over it. The other three
lane writes move to 3.2.0 too (one version per node type per pipeline) with the
parameter off, so their output is unchanged. The layout,
`turns` and `faces_appearances` (which read their inputs from configuration references)
are unchanged.

## 1.8.2 — materialize beside the partition, and the segment's own guest label (fix)

On a test deployment a window run that closed an interview spent about 40 s in `Wave_0`'s summarize
branch, [Summarize Live Interview](../../../nodes/summarize-live-interview/README.md) (about
20 s) then [Materialize Entity Graph](../../../nodes/materialize-entity-graph/README.md)
(about 19 s), while the other `Wave_0` branches took about 23 s, so `decide` waited on it.
1.8.2 keeps `summarize` in `Wave_0` and runs `materialize` in `Wave_1`, beside the
partition chain. `summarize → materialize` is ordering-only (`isPrimary: false`), so
summarize's `on_failure: end_branch` feeds no step outside its branch, and a new
ordering-only `faces_detect → materialize` edge places materialize one stage later.
Materialize reads its actions from `{{nodes.summarize.output.pending_actions}}`, as
before. If summarize fails, that reference does not resolve, materialize fails and ends
its own branch, and `ack` leaves the claimed actions pending for the next run, as in 1.8.1.

Every reconcile step runs [Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
1.7.1: a `continues` claim that shares the segment's own guest needs no title similarity,
and a participant the segment labels `side: guest` is a guest even when the source's
recorded hosts list them.

## 1.8.3 — the apply in its own run, and a raced partition retry (fix)

The window run now holds per-window work only: frames, partition, speakers, voice match,
faces, reconcile and decide, and the lane writes. Summaries and materialize cover several
windows (an interview or story that closes), so they run in an **apply run**:

- `apply_sweep`, a schedule trigger every minute with `payload_override: {sweep: apply}`,
  starts a groupless run whose `classify` ([Live Hour Advance Prepare](../../../nodes/live-hour-advance-prepare/README.md)
  1.5.0) lists the open hours with pending actions in their own outbox or their source's
  stories outbox; `redrive` starts one spawned run per hour.
- Spawned starts are grouped by `{{trigger.params.group}}` (`groupKeyByOrigin.spawned`).
  Every re-drive item names its group: the hour for a finalize re-drive or a post-close
  run, the source for a stories-only run, and `{hour}#apply` for an apply run, so an apply
  run never shares the hour's single-flight group and never delays a window run.
- The apply run goes `classify —apply→ apply_pending → summarize → materialize →
  apply_ack`. `apply_pending` and `apply_ack` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.7.2) address the hour's document with `hourAssetId`; `apply_ack` routes
  `finalized`/`closed` to the seal like the other acks.
- The window run keeps `pending` as the fork of its parallel stages with `claim: false`,
  and `ack` reads no materialize step. A finalizing hour is left to its close run, which
  applies what remains through the story trio before it commits `final`.

`partition_guard` runs [Guard Partition Output](../../../nodes/guard-partition-output/README.md)
1.2.0, and `live_partition_retry_reasoning_effort` defaults to `medium,high`: a retry
submits both at once and keeps the first usable answer.

## 1.8.4 — a bounded partition tail, and validate at high effort (fix)

The tail a window partitions starts at the oldest open segment, so one long open interview
made every window re-partition all of it. On a 55-minute interview the partition wait rose
from about 9 s in its first ten minutes to 28 s in its last ten, and 16 window runs of the
hour passed 60 s. 1.8.4 bounds it:

- `prepare` ([Live Hour Advance Prepare](../../../nodes/live-hour-advance-prepare/README.md)
  1.6.0, `maxTailSeconds: ${live_partition_max_tail_seconds}`, default 600) cuts a longer
  tail whose oldest open segment is long at `tail_cut_ms`, the first cue at or after the
  newest cue minus the bound. It never cuts past the analysed range's start or within
  120 s of the segment's stored end. The cut-off part is given to the prompt as the last
  settled segment. `0` reads the whole tail, as 1.8.3 did.
- `decide` ([Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.7.3, `tailCutMs: {{nodes.prepare.output.tail_cut_ms ?? null}}`) joins the
  partition's first part back to the open segment, which keeps its start, participants,
  guest start and break spans. An open interview of four minutes or more keeps its
  opening cues while a run still sees them, so its summary and story excerpt still read
  the opening.

`validate` retries its whole-hour reference at `high`. 1.8.3 passed it
`live_partition_retry_reasoning_effort`, whose `medium,high` default only the partition
guard accepts, so every post-close run failed in validate-hour.

## 1.8.5 — faster windows, one interview across the presenter's piece, whole-interview titles (fix)

Timing, measured on a test deployment over two hours of 1.8.4 (117 window runs, p50 47.2 s, p95
58.6 s, 4 over 60 s): the critical path was the voice chain and the partition, with one
step hop after another. 1.8.5 takes three off the path of every window run.

- `classify` ([Live Hour Advance Prepare](../../../nodes/live-hour-advance-prepare/README.md)
  1.7.0, `windowRoute: window`) routes a window run straight to `prepare`. The coverage
  step only an hour's completion needs stays on `go`, and `prepare` reads
  `coverageReady: {{nodes.coverage.output.ready ?? null}}`.
- After `decide` the story lane is the one routed step, with `passThroughInput`, and the
  interview lane runs in `Wave_2` beside the speaker turns, appearances and voice store.
  1.8.4 wrote the interview lane first and started the other four after it.
- `live_partition_max_tail_seconds` defaults to 300 (was 600). The partition wait grew
  with the tail: about 9 s under 40 cues and 12.5 s at 60 to 80.

Content:

- Every reconcile step runs [Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.7.4: two parts with the same interviewer and guest are one interview across a short
  monologue about the guest as well as across breaks and promos.
- `summarize` and `story_summarize` run [Summarize Live Interview](../../../nodes/summarize-live-interview/README.md)
  1.3.0 with `prompt.interview.summary_titled_live`
  ([Interview Summary And Title (Live)](../../prompts/interview-summary-titled-live-prompt/README.md)).
  An answer only too long is cut to the sentence limit instead of skipped, and the title
  written from the whole interview names it: `materialize` and `story_materialize`
  ([Materialize Entity Graph](../../../nodes/materialize-entity-graph/README.md) 1.16.0)
  rename a minted interview to it, and `apply_ack` and `story_ack` record it on the
  hour's segment (`summarizedActions`), so the interview lane carries it from the hour's
  finalize.
- `faces`, `faces_appearances` and `faces_seal` run [Assign Hour Faces](../../../nodes/assign-hour-faces/README.md)
  1.0.3: the post-close run's final resolve goes out in batches of five faces.

## 1.8.6 — a failed partition job is retried, the matched person's name, one interview across a change of topic (fix)

- The partition guard runs [Guard Partition Output](../../../nodes/guard-partition-output/README.md)
  1.3.0 and takes the partition step's job handle directly: it polls the job every
  second and reads its answer, so `partition_wait` and `partition_collect` are removed.
  A job that failed is retried like a placeholder answer. Behind the wait a failed job
  failed the window run: on a test deployment two window runs failed on `INTERNAL_ERROR` when the
  model's answer was stopped by its content filter.
- Every reconcile step runs [Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.7.5. A participant whose face or voice matched a person is named by that person's
  own name in the summary request, its cue labels and the titles, with the transcript's
  spelling among the variants the summary replaces (two summaries had written the
  host's transcript spelling). An interview that starts where the one before it ends,
  with the same speakers and a named guest in both, is one interview.

## 1.8.7 — stories follow the model's call (fix)

- Every reconcile step runs [Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.8.0. A `continues` claim is accepted unless the story is closed or beyond
  `storyMaxGapSeconds`. An introduction joins the interview it introduces, and the
  hour-close merge joins only adjacent stories sharing a key person or organization and
  not in hard conflict (two interviews with different guests, no shared key person or
  organization once the guests' employers are left out), or a continuation that met a
  closed story. Each of rounds 1-7 of the test-deployment validation
  had found a story the old title and key-entity checks split or merged wrongly.

## 1.8.8 — one conversation is one interview, and the card names the person (fix)

- Every reconcile step runs [Reconcile Live Partition](../../../nodes/reconcile-live-partition/README.md)
  1.8.1. An interview straight after another with the same guest voice and a host in
  common continues it, even before every host has spoken in it, and the
  first one waits a little longer to settle while the next is new. Two adjacent stories
  still open at hour close merge when they have the same named guest. A person this
  hour minted for a guest's spoken name takes the card's name. Beside a named host, a
  speaker nothing identifies is not a guest. Found by the first test-deployment validation of
  1.8.7.
