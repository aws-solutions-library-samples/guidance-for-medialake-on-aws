# Reconcile Live Partition

`reconcile-live-partition` · latest **1.0.1** · runs as `lambda`

> Folds a live hour's tail partition into interview, link, voice and lane actions, assigns parts to stories, and decides who each hour speaker is by one precedence.

The decide and acknowledge steps of `live-hour-interviews-incremental`. A live hour is
partitioned again on every transcript commit, but only its unsettled tail; this node folds
that partition into the hour's pipeline state (`hour`, grouped by the hour asset).

- **Clip.** Segments ending at or before `settled_until_ms` are dropped, one starting
  before it is clipped to it; a remnant shorter than 5 s folds into the next segment.
  Settled segments never change.
- **Match, split, merge.** Open segments, in `seq` order, take the earliest unclaimed
  partition segment they overlap and keep their `seq`. A second segment on one open
  segment is a split (a new `seq`); an open segment whose time another took is merged
  into it (the lower `seq` survives); one nothing overlaps is retracted.
- **Settle.** A segment settles when the next one has held (same `seq`, start within
  5 s) for `settleK` consecutive runs (default 2), or for one fewer when the model marked
  it ended (`open: false` while it was last). Only a prefix settles. A finalize run settles
  every segment, the last ending at the hour's end, and commits `status: finalizing`.
- **Commit.** This run's frame readings go into `readings` with `update` (keyed by time
  and speaker, so a repeat is a no-op), then `hour` with `put` at the revision read, with
  `processed_until_ms` at the run's head. Readers ignore readings at or past
  `processed_until_ms`, so a crash between the two writes leaves nothing anyone reads. A
  revision conflict re-applies the same partition to the fresh state; a fresh state
  already at this head is a no-op (`skip`).
- **Modes.** `shadow` records no action: the state is the result, compared with the
  whole-hour reference by `validate-hour`. `decide` adds the interview actions to
  `outbox.pending` in `materialize-entity-graph` 1.4.0's shape: `upsert_interview` when an
  interview of at least `minInterviewSpeakers` speakers and `minInterviewSeconds` settles
  (`provisional: on_close`, minted `final` under `live-interview:{hour}:{seq}`), or when
  it opens (`on_open`, minted `live`); `close_interview` when a minted live one settles;
  `merge_interview` and `archive_interview` for a minted one that merges or is retracted.
  `ack` removes the applied ids, counts an attempt on each failed one, moves one that
  reached `deadLetterAfter` attempts (with its dependants) to `outbox.failed`
  (`LiveHourActionDeadLettered`), and commits a finalizing hour `final` and out of the
  `open-hours` index.

Routes: `shadow` or `live` after a reconcile, `skip` for a no-op, `finalized` or `done`
after an acknowledgement. State: pipeline slots `hour`, `readings` and `open_hours`
(read and write).

### 1.1.0 — hour speakers and stored voiceprints. `decide` and `shadow` take the results of
[Assign Hour Speakers](../assign-hour-speakers/README.md) (`speakers`, `voicePersistence`,
`speakerMap`, `speakerMerges`, `voiceCandidates`), its cross-hour `voiceMatches`, the live
prompt's `partitionSpeakerMap` and the run's resolved `people` (collect-entities'
`lookup.person`), and in that order:

- fold merged hour speakers through the hour (`hour.speakers`, every segment's
  participants, `hour.voice`), except a merge of two speakers the hour knows to be two
  people (different card or confirmed names, or different bound persons), which is
  dropped and reported in the output's `voice.merges_refused`;
- in `model_hint` mode apply the prompt's `speaker_map` where it names a known hour
  speaker and is one-to-one inside a window (two speakers of one window never become one);
- record each hour speaker's window-local ids in `hour.speakers[H].locals`.

With the switch `persistent` (and speakers by voiceprint):

- **Name evidence.** A speaker named by its own lower third (`name_source: own_turn`) or a
  human confirmation whose person is resolved is tagged `via: card`. A card that names a
  speaker the hour had tagged by voice as someone else wins; the voice result becomes a
  `card_conflict` proposal and `LiveHourVoiceConflict` is counted. A card that binds a
  person another speaker of the hour holds by voice revokes that voice tag (the speaker's
  record loses the name the tag gave it), with a `card_conflict` proposal and a counted
  conflict, so one person is never two speakers of one hour.
- **Voice tags.** A speaker is tagged `via: voice_match` only when its best person has at
  least 2 votes with a mean similarity of `tagMinScore` (0.85), leads the runner-up by
  `tagLead` (0.05), is not claimed by another speaker of the hour, and the hour's own card
  does not name it as someone else. Only voiceprints bound by name evidence are stored, so
  only they vote, and a tag can never chain voice to voice. Any other candidate at or
  above `proposalMinScore` (0.8) with 2 votes goes to `hour.voice.proposals` with its
  reason; a proposal names nobody.
- **Storing (finalize only, 1.3.0).** A mid-hour card binding can still turn out to be
  someone else's, and an attached voiceprint has no way back, so only the finalize run
  stores. It first drops a card tag that went stale (the speaker's record no longer carries
  that name as card evidence) and the card tags of a person card-bound to two speakers of
  the hour (`card_not_one_to_one` proposals; one person has one voice in an hour). Then,
  for each card-bound speaker left, up to three of its best voiceprints with
  at least `storeMinSeconds` (2 s) of clean audio are selected: they are the run's
  `vectors` output, which `store-embeddings` writes keyed
  `{hour}#seg:{start}-{end}#opt:speaker`, the keys are recorded in `hour.voice.stored`
  before the write, and an `attach_voice_evidence` action binds them to the person. The
  action is emitted in `shadow` too, so shadow mode builds cross-hour voiceprints.

`ack` reads the apply step's `applied` and `failed` from its input when those settings are
blank, records applied attaches in `hour.voice.attached`, and moves the keys of an attach
that was dead-lettered, or of a stored speaker never attached when the hour goes final, to
`hour.voice.discard`. An attach dead-lettered on a 409 (the voiceprint is already held by
another person) also raises a `pointer_held` proposal for that speaker and person and
counts `LiveHourVoiceConflict`. It then deletes them from the speaker index
(`DELETE /indexes/vector-routes/audio-speaker-segment/vectors` with `keys`) and clears
them; a failed delete retries the step and the keys stay queued until it succeeds.

The run's output also carries `pending_actions` (the committed outbox, the apply step's
batch), `asset_id`, `modality` and `model` for `store-embeddings`, and `voice` (what the run
did with speakers and voiceprints).


### 1.3.0 — `on_open` mints at first sight

Under `provisional: on_open` an open interview is minted `live` the first run it is seen with
two or more speakers (`opens_live`), not once 60 s of it are transcribed: waiting for the
minimum put the live entity 176–411 s after the interview's start on a test deployment, against
180 s. The duration half of the minimum is judged at the settle, where an interview
that ends short is archived, closed `final` first.

### 1.3.0 — interviews across an ad break

With `dialogue-interview-extraction-live-prompt` 2.0.0 a partition names ad breaks and promo
blocks as `ad_break` segments and marks an interview that resumes after one with
`resumes_interview`. `join_across_breaks` joins the interview, the break(s) and the resumed
part into one segment (also when the same two or more hour speakers are on both sides; never
across a break over 600 s or to a different guest), recording `parts` and `breaks`. A break
alone never settles the interview before it: the interview and its breaks wait until a
segment other than a break has held `settle_k` runs. The entity spans the overall start to
end with `parts` and `breaks` in its metadata, every link carries `parts`, the minimum is
measured on the speaking time, and the lane writes one row per part (`part`, `parts`) and
one `ad_break` row per break.

### 1.3.0 — a settled interview that was never minted

A segment is minted in the run that settles it, and a settled segment is never revisited.
Every `decide` run, finalize and the model-free close now also mint any settled interview
that meets the minimum and has no entity (`_mint_settled_backstop`, `final`,
`closedReason: complete`). It catches what settled while the pipeline ran in `shadow` (which
emits no action) before it went live: on a test deployment two interviews of over five minutes each in
the 08:00Z hour had no entity for that reason. A `shadow` run still mints nothing.

### 1.2.0 — live entities, the lane and the close

- **Live entities.** `decide` mints an interview when it settles,
  directly `final` (`provisional: on_close`), and adds its links to the same outbox:
  `set_participants` (`contains-interview` from the hour, `has-participant` from the
  interview and from the hour, `features-organization`, `about-topic`), `upsert_mention`
  (people and places the interview mentions, from the interview and from the hour), each
  depending on the `upsert_interview`. Every link is closed: it carries the interview's
  `startTime` and `endTime` (the on-screen speaker's starts at the card's time). From 1.0.1 a `has-participant` link also
  carries the participant's `role` when the extraction read one (a job title such as
  "Managing director"; nothing is written for a participant without one). The endpoints come from `lookup`, `collect-entities`' lookup (keys
  `person`, `mentionedPerson`, `onScreenSpeaker`, `topic`, `organization`, `location`),
  folded into `hour.resolved`, so a later run or the close still knows them; a speaker
  bound or tagged by voice falls back to its person. A mention of someone the hour hears
  speaking is not written, and a person mentioned earlier who speaks later has the
  mention retracted (`retract_mention`, with the anchors it was written with). A card that
  later names a speaker of a written interview re-points its two `has-participant` links to
  the card's person (`retract_mention`, then `set_participants`), or, when the card name
  resolves to no one and the earlier person is the one this hour minted for the spoken
  name, emits `rename_participant` (spoken form kept as an alias); a person that existed
  before the hour is never renamed. Under `on_open` the live interview carries no
  link until it settles. Interview metadata leaves absent values out (no `null` for a
  typed field) and records `lastAnalysedAt`.
- **The lane.** `lane_items`, `lane_from_seconds` and `lane_to_seconds` are the interview
  rows of the range the run changed: from the hour's tail start *before* the run (so the
  rows of segments settling in this run are rewritten) to its head; a finalize and a close
  write the whole hour, from 0 to its end, so a row a lost lane write left `live` ends
  `final`. An open interview is `status: live` (the lane view's "In progress"); a settled
  one that met the minimum is `status: final` with `interviewEntityId`; one below the
  minimum has no row. Wire them to `update-asset-metadata`'s `itemsSourcePath`,
  `sliceStartSeconds` and `sliceEndSeconds`. Shadow runs return null bounds and no rows,
  so the lane step (with `skipIfEmpty`) writes nothing.
- **Close (`close_only`).** Taken when classify recorded `hour.closing`, or by
  `mode: close_only`. No partition is read: every open segment settles at
  `min(hour_end_ms, processed_until_ms)` (a stalled hour has no end, so its last processed
  point), one starting at or past it is dropped, and each interview meeting the minimum is
  minted `final` with `closedReason` (`stalled`, `finalize_failed`, or `complete` for a
  silent hour). `outbox.pending` is kept, no voiceprint is selected, and the hour is
  committed `finalizing` with `closed_via: close_only`. A `finalizing` hour (an
  acknowledgement that never ran) is not reconciled again: its pending actions and lane
  rows are emitted as they stand.
- **Acknowledge.** Routes `finalized` after a normal finalize (validate, then seal),
  **`closed`** after a close that is not a stall (seal only), and `done` after a stalled
  close (its timeline is still open, so it is not sealed). A forced close (`stalled` or
  `finalize_failed`) emits `LiveHourFinalizeForceClosed` with the dimensions `Deployment`
  and `Deployment, reason`, which the pipelines service stack alarms on.
- **`shadow: true`** runs `decide` as `shadow`; the package binds it and
  `collect-entities`' `resolveOnly` to one variable.

### 1.3.0 — failure injection

A new `faultInjection` setting (pipeline variable `live_hour_fault_injection`, off when
empty; the entry format is in `live-hour-advance-prepare`'s README) hosts two of the
live-hour pipeline's injection points in `shadow` and `decide`:

- **`kill_after_readings`**: the run fails with a permanent error after the `readings`
  write and before the `hour` commit. Readings at or past `processed_until_ms` are ignored
  by every reader, and the next run's repeat of the write is a no-op.
- **`kill_after_decide`**: the run fails after the `hour` commit, before its actions are
  applied and acknowledged. They stay in `outbox.pending`; the next run's
  `pending_actions` carries them with their ids, and a duplicate of the killed run's
  event is `covered`.

Each fires `times` times per hour (default 1), counted in the pipeline-scope `faults`
slot of the hour's group before the error. 1.3.0 adds that slot (read and write).

### 1.4.0 — interview summaries

An interview's description was its one-line boundary reason. In `decide` an interview that
becomes final (a settle, a finalize, or the backstop that mints a settled one) now also gets
one `summarize_interview` action, after its links, with `dependsOn` its `upsert_interview`
when it is minted in the same run. The action carries the final metadata (with
`summaryStatus: pending`) and a `request` for
[Summarize Live Interview](../summarize-live-interview/README.md): the span in ms from the
hour's start, its `parts` with the ad breaks cut out (`[start, end]` without a break) and
`breaks`, the participants with the person each is (`personId`), the hour's speaker names,
the distinct participant affiliations as `organizations`, the topics, place names and
mentioned people. That step writes the description into the action and into the same-seq
`upsert_interview` or `close_interview`; `materialize-entity-graph` 1.7.0 applies it.

A model-free close (`close_only`) asks for no summary: its interviews keep the boundary
reason and record `summaryStatus: not_run`, `summaryReason: closed_without_model`. The new
setting `summarizeInterviews` (pipeline variable `live_interview_summaries`, default true)
switched off emits no action and records `summaryStatus: skipped`, `summaryReason:
disabled`. A live (`on_open`) interview keeps the boundary reason until it is final.
### 1.5.0 — live stories and the guest start


**Guest start.** `decide` takes `transcript` (the speaker step's
`transcript`, the cues the partition prompt saw). For each interview, `guest_start_ms` is
the start of the first cue of a participant whose `side` is `guest` (a missing side counts
as guest here) that starts inside the interview and outside every `ad_break` of the
partition, kept only when it is at least 2 s after the interview's start. An interview
joined across a break keeps the first part's value. The final interview's
`entity.interview` block and its `contains-interview` link carry it as `guestStartTime`
(`hh:mm:ss.sss`). A run without a transcript keeps the value an earlier run found; one that
does not parse computes none and counts `LiveGuestStartUnavailable`.

**Stories (`liveStories` true, `decide` only).** The new module `stories.py` (pure) assigns
every interview the run mints final and every monologue of 20 s or more that it settles,
in time order, to the source's stories:

- the prompt's `story` claim (`dialogue-interview-extraction-live-prompt` 3.0.0) is
  checked against the contract; an invalid one is `new`, titled by the subject
  (`LiveStoryClaimInvalid`). A `continues` or `new` claim with a null `title` (the output
  schema allows it, and the model sends it when it carries on an open story) is valid and
  takes the subject as its title;
- the segment's key entities are the claim's key people, organizations and places
  (resolved through the `storyPerson`, `storyOrganization`, `storyLocation` lookups, an
  unresolved name kept as `name:<folded>`) and the participants with `side: guest` with
  their affiliation. Hosts (`side: host`) are recorded and removed; mentioned people and
  the segment's places are never key entities;
- `continues` is accepted when the story is open, shares a key entity and lies within
  `storyMaxGapSeconds` (default 1,200) of its nearest part, in absolute time
  (`hour.origin_ns`). A refusal starts a separate story and a `possibly-same-story`
  proposal from the newer to the older story with `reason: assignment_disagreement` and
  `failedCheck` (`LiveStoryAssignmentRefused`, dimension `check`). `new` starts a story and
  proposes `possible_continuation` to every other open story within the gap that shares
  two key entities. Code never merges and never moves a part;
- a story's mint key is its first part's (`live-story:{source}:{hour}:{seq}`); a monologue
  part is minted `live-monologue:{hour}:{seq}` with a `contains-monologue` link;
- a story goes final `storyIdleSeconds` (default 1,800, never below the gap) after its last
  part in the source's settled media time, at its 200th part, or (in `ack`) when an
  `upsert_entity`, `update_entity_metadata` or `summarize_story` on the story entity fails
  with `ENTITY_MERGED`, `ENTITY_TRASHED`, `ENTITY_PURGING` or `NOT_FOUND`. Link failures
  never close a story;
- the settled media time is the least settled point of the source's hours still `open` in
  `stories.hours`. An `open` entry no run has refreshed for `storyIdleSeconds` + 10,800 s
  (an hour the sweep abandoned) is stale and no longer holds it back; a live hour's runs
  rewrite their entry at least every 900 s.

With `liveStories` false, a `decide` run or close on a source that already has a stories
document assigns nothing but still records its hour (`final` at a finalize or close) and
closes idle stories, so the stories of a source go final after the switch is turned off.

The stories live in the `stories` slot (group = the source asset id, shape
`live-source-stories/1`) with their own outbox (ids `s{n}`): `upsert_entity`,
`update_entity_metadata` (the complete `entity.story` block, `metadataNamespace` always
set), `set_links` (`part-of-story`, `contains-story`, `contains-monologue`,
`has-key-entity`, `possibly-same-story` with `skipIfEitherDirection`), `delete_links`
(`has-key-entity` at a close) and one `summarize_story` per story touched, after its
metadata. A newer metadata write, summary or `contains-story` of the same story (and hour)
replaces the pending older one. The document is committed **before** the hour; a stories
conflict re-reads stories, an hour conflict re-reads both, and a re-settled segment reuses
its story through `parts_index`. It keeps under 2 MiB (text is trimmed first); a
`StateTooLarge` closes the largest story and retries once (`LiveStoryStateTooLarge`). An
hour without `origin_ns` takes no parts (`LiveStoryHourWithoutOrigin`).

`pending_actions` is the hour's pending actions followed by the stories outbox's, less a
`part-of-story` that waits on another hour's interview upsert (`dependsOnHour`) while that
hour is `open` and not stale in the stories document: only that hour's batch can mint the
interview, so another hour's run (or the stories-only run) posting the link first would
fail and count an attempt toward the dead letter. Once that hour is final or stale the link
is offered to every batch again.
`story_lane_items` (`story_lane_from_seconds` 0, `story_lane_to_seconds` the hour's end)
carries the hour's `editorial.stories` rows from `hour.story_lane` (a band per story, then
its parts, each with the story entity id in `storyEntityId`; `storyRef` is a `reference`
field and stays unset) when the run added a part, at a finalize, a close and the `finalizing` re-run;
rows are never removed by a close. Every stories commit writes the source's entry in the
`open_story_sources` slot (the open-hours buckets), removed only when it has no open story
and nothing pending.

**Stories-only run.** With `storiesClose` true (`live-hour-advance-prepare` 1.3.0's
`stories` route), `decide` reads no hour, closes stories idle for `storyIdleSeconds` of
wall time when no hour of the source is open (and not stale) in the document, and routes
the new `stories`
output with the stories outbox's pending actions; `ack` acknowledges only the stories
document and routes `done`. `ack` reads `s…` ids against the stories outbox with the hour
outbox's attempt and dead-letter rules (`LiveStoryActionDeadLettered`) and ignores `p-`
ids. With `liveStories` false, no transcript and no stories document for the source the
node decides as 1.4.0.

State: 1.5.0 adds the pipeline slots `stories` and `open_story_sources` (read and write).

### 1.6.1 — the labels read stays under the WAF's query-string cap (fix)

The voice labels read goes out in requests of 25 person ids, merged into one answer. 1.6.0
sent up to 50 ids in one query string; the API's WAF refuses one over 2,048 bytes with a
bare 403, so on a busy live hour the decision point degraded (`fusion.reason: read_403`)
and decided nothing. Everything else is 1.6.0's.

### 1.6.0 — one decision point for who a speaker is (person-faces)

(U9b).

**What `decide` reads** (and the model-free close, before its closing links):

- the faces branch: `speakerFaces` and `facePeople` (`assign-hour-faces`' `faces_assign`
  output) when the run's `n_faces` step ran; otherwise, on the close paths, the same fields
  from the `hour-faces` pipeline document through the new read-only `faces` slot, with its
  `card_pairs` and `assignment_id`;
- the voice registry: `GET /entities/voices/labels?assetId={hour}` (the cluster person,
  name and `boundVia` of every hour speaker under `speakerAssignmentId`, which the hour
  remembers in `fusion.voice_assignment_id` for the close paths; the status of the hour's
  persons, so a deleted or erased person names nobody and a merged one follows its
  survivor);
- the reviewers: `GET /entities/identity/human-decisions` under the current voice and faces
  assignment ids (`S{k}` for hour speaker `H{k}`, `F{n}` for a face).

**The decision** (`src/precedence.py`, pure). For each hour speaker, the highest row with
evidence decides:

| Row | Evidence | `personId` | `nameSource` |
|---|---|---|---|
| 1 | a confirmation in the hour or a `HUMANDECISION#` | yes | `human` |
| 2 | the speaker's own name card | once resolved | `name_card` |
| 3 | the voice cluster's person and the face's person agree | yes | `voice_face_match` |
| 4 | the voice cluster bound to a person | yes | `voice_match` |
| 5 | the face the co-occurrence rule names, with a name-grade basis | yes | `face_match` |
| 6 | the sentence voice tag | yes | `voice_match` |
| 7 | a spoken name | no | `transcript_inference` |

A face's name-grade basis is an identify at 99 or more, a face cluster bound via a card or a
reviewer, or a reviewer's decision on the face; a face bound through a voice never supports
rows 3 or 5. When rows 4 and 5, or 4 and 6, name different people, none of rows 4 to 6 is
used and the speaker falls to row 7 (rule that disagreeing biometrics are evidence
for neither). On screen, a reviewer's decision on a face and then the hour's card + face
pair (resolved by the hour's names now) override what `assign-hour-faces` decided.

The decision is stored on `hour.speakers[H].decided` (`person_id`, `name`, `name_source`,
`row`) once per run, after the voice tags and before the actions are emitted (so the links,
the summaries and the stored decision name the same person), and the evidence on
`hour.fusion.evidence`. The identity reads are repeated when the hour's revision moved
before the commit, so the decision is made on what was read for that revision. A
reviewer's decision (row 1) on a speaker of an interview already minted re-points the
links to that person (or writes them, when the speaker was linked to nobody), retracts the
hour's earlier mention links of that person, and no later card re-points them elsewhere
(`live.late_card_changes`, run by every decide run and by the model-free close). A card
whose person was deleted or erased is no name evidence (its name is dropped too, and the
persons the labels read reports deleted or erased are kept on `hour.fusion.gone` so the
participant name fallback never names them), and a
speaker's cached person is used for its current name only while the voice tag that set it
carries that name. With no person decided, the participant is resolved by the decided name
before the segment's older one. Voiceprints are picked after the decision
(`_voice_store`), and a speaker a reviewer named as someone other than its voice tag
stores none. `live.participant_id` reads it first, so the voice registry's and
the face's persons now reach the interview participants (backlog item); a
speaker the decision leaves without a person falls to the participant's name as before.
`assign-hour-speakers` 1.2.0's turn rows and `assign-hour-faces` 1.0.0's appearance rows
read the same fields.

**What it sends.** Every lower row naming someone else than the deciding row is one
`evidence.conflict` (`POST /entities/identity/conflicts`, subject `S{k}` under the speaker
assignment; an on-screen override is subject `F{n}` under the faces assignment). A
speaker whose own card names P1 while row 3, 4 or 5 names P2 is an agreement for `POST
/entities/identity/evidence-agreements` (with the hour's carded persons), where the
entities domain may merge name variants. In `decide` mode both are queued on
`hour.fusion.pending` (100 each; a full queue keeps what it holds, counts the rest on
`fusion.pending_overflow` and a later run derives them again while their evidence stands)
and committed with the decision that found
them; they are sent only from the committed hour, so a run that loses its revision check
never sends evidence the hour did not keep. What was sent moves to `hour.fusion.raised` /
`agreed` (400 each) in a separate update, so a run raises nothing twice; what failed
transiently stays pending for the next run, the finalizing re-drive or `ack`. A labels or
human-decisions read whose body is unreadable or not an object counts as a failed read,
never as an empty answer. A failed identity read keeps the hour's earlier decisions
(`LiveHourFusionDegraded`). Output: `fusion: {status, reason, decided, conflicts_raised,
agreements_sent, auto_merged}`.

**Both voice stores**. `voice.stores` puts the tag (made by voice) and the
cluster into the one record; their disagreement also stays a `voice.voice_tag_conflict`
proposal, raised by `assign-hour-speakers`' bind call and shown in the one review queue.

New settings: `speakerFaces`, `facePeople`, `speakerAssignmentId`, `policyRef` (default
`live-hour-interviews`). State: the pipeline slot `faces` (read).

### 1.7.0 — the apply one run later, the close handed off, and the live story rules (feature)

- `mode: pending` claims the hour's pending actions and the source's stories batch
  (`hour.outbox.claimed`) and passes its input through on `output` with
  `pending_actions`; the live hour template applies them beside the speaker steps.
- `decide` leaves its new actions for the next run (and drops what this execution
  claimed from `pending_actions`), embeds each `summarize_interview`'s transcript as
  `cues` (at most 40,000 characters), and emits no lane rows in `shadow`.
- `ack` with `deferFinal` keeps a `finalizing` hour open while actions remain and routes
  `apply` with them; the story trio's ack commits `final`. A committed close moves the
  hour's `open-hours` entry to `post_close` (a stalled close is dropped as before), and
  `mode: post_close` removes it and routes `finalized` (validate-hour is due) or `done`.
- Stories: one story per segment (a re-settled seq overlapping another seq's part by at
  least half of the shorter takes its story; a retracted or merged seq leaves its story);
  a continue needs `same_subject` or `same_event` evidence and a subject similarity of at
  least 0.25 (else refused as `subject`); a new story joins an open story of the source
  whose title similarity is at least 0.6 inside `storyMaxGapSeconds`
  (`assignedBy: same_subject`); the story lane draws one band per uninterrupted run.
- An interview that settles with no non-host participant is a monologue.
- Interview names, lane labels and headlines and summary requests name participants by
  the resolved person's own spelling (`hour.resolved_names`); an all-caps card name is
  title-cased.

### 1.7.1 — a segment's own guest label wins (fix)

- A `continues` claim whose target story shares the segment's own `side: guest`
  participant is accepted without the 0.25 subject-similarity check, so a guest's
  introduction and the interview that follows stay one story (on a test deployment both guest
  interviews of one hour were split from their introductions at similarity 0.10 and 0.22).
- A participant the segment labels `side: guest` is a guest even when the source's
  recorded hosts list them, so the interview is not rewritten as a monologue. The
  recorded hosts still decide for a participant whose side is missing.
- That guest stays a story key entity and is removed from the source's recorded hosts
  (one `side: host` label used to record a person for good).

### 1.7.2 — the apply in its own run (fix)

- `pending` and `ack` take `hourAssetId`. With it set they claim from and acknowledge
  that hour's document in its own state group, so the live hour template's separate
  apply run (grouped `{hour}#apply`, apart from the hour) applies the hour's summaries,
  interviews, stories and links without holding a window run or the next window back.
- `pending` with `claim: false` passes its input through with no claim and no state
  read: the window run keeps it as the fork of its parallel stages.

### 1.7.3 — a bounded tail joins back (fix)

- `decide` takes `tailCutMs` ([Live Hour Advance Prepare](../live-hour-advance-prepare/README.md)
  1.6.0's `tail_cut_ms`): where a bounded tail starts inside the hour's oldest open
  segment. When the partition's first part is the same kind as that segment, it is the
  segment carrying on: it starts at the segment's start again and keeps the segment's
  participants (a field the new part leaves empty takes the stored one), mentions,
  topics, places, on-screen speakers, guest start and break spans before the cut.
  Otherwise the segment ends where the part starts, with its stored fields.
- An open interview of four minutes or more keeps its opening (`head_cues`, at most
  20,000 characters of cues) while a run's transcript still reaches its start. The
  `summarize_interview` it emits when it settles, and its story excerpt, read that
  opening with the cut tail. A settled segment drops `head_cues`.
- Without `tailCutMs` the node behaves as 1.7.2.

### 1.7.4 — one interview across the presenter's piece, and whole-interview titles (fix)

- `decide` joins two parts with the same interviewer and guest across a short monologue
  as well as across ad breaks and promos. The monologue may be at most
  three minutes, must not start a new story by its story claim, and is spoken only by
  the interview's own speakers or names one of its named people (among its mentioned
  people, or by surname in its subject). It becomes the interview's speaking time: drawn
  in the part before it when it follows that part directly, otherwise a part of its own.
  A different interviewer or guest still splits.
- Such a monologue right after an interview keeps the interview open, as a break does,
  until the segment after it has held `settleK` runs.
- The stretch between the parts stays inside `storyMaxGapSeconds` and 600 s.
- `ack` takes `summarizedActions` (the summarize step's `pending_actions`). Each applied
  `summarize_interview` whose result carries a `title`
  ([Summarize Live Interview](../summarize-live-interview/README.md) 1.3.0) records it on
  that seq's segment. The interview lane's `headline` and a later entity write use it
  instead of the partition's subject. The hour's finalize rewrites every row, so the
  lane carries the titles from then on. `ack` reports the seqs in `retitled`.

### 1.7.5 — the matched person's name, and one interview across a change of topic (fix)

- A participant whose hour speaker the decision matched to a person (by face or voice)
  is named by that person's own name when the hour's name lookup did not find the
  person, because the transcript spelled the name another way. The `summarize_interview`
  request's participants carry that name with the transcript's spelling among their
  `variants`, its `speakers` label the matched speaker by it, and the canonical titles
  use it. [Summarize Live Interview](../summarize-live-interview/README.md) replaces a
  variant the model echoes, so the description, the title and each person's sentence use
  the person's spelling.
- `decide` joins an interview that starts within 5 s of the end of the one before it,
  with nothing between them, when it continues that interview: the prompt marks it
  `resumes_interview`, or the same speakers converse and a named person other than a
  host is in both. The joined interview is one continuous span. A
  different guest still splits.

### 1.7.6 — an introduction and its interview are one story (fix)

- A `continues` claim with `same_event`, `same_subject` or `same_key_entities` evidence
  is accepted when the part starts within 30 s of the story's nearest part, no other
  story's part lies between them, and the two share a key person or organization.
  Subject-title similarity (`SUBJECT_MIN`) no longer vetoes such an adjacent part; it
  still applies to a part further away. `same_key_entities` now counts as evidence.
- At hour close, and in any run that closes a story, two final stories of the source
  whose parts are adjacent (at most 30 s apart, nothing between them) and that share a
  key person or organization are merged. The shorter story's parts, their
  `part-of-story` links, its parts-index entries and its rows on this hour's story lane
  move to the longer story. `merge_interview` archives the shorter story naming the
  survivor, after the shorter story's pending actions. The merged-away story's parts
  must all be in the hour that runs the merge.
- A tombstone keeps the story's end, its key people and organizations and up to 16
  parts without their text, so a story that closed before the hour ended can still be
  merged.
- `LiveStoryMerged` counts the merges of a run.

### 1.8.0 — the model's story call is trusted (feature)

- A `continues` claim is refused only when the story is not open (`story_not_open`) or is
  more than `storyMaxGapSeconds` from the part (`gap`). The `entities` and `subject`
  checks, `SUBJECT_MIN`, `CONTINUE_EVIDENCE`, the 30 s adjacency exception and
  `NEARBY_SHARED_MIN` are gone: neither title similarity nor entities refuse a claim, and
  a part may continue a story with another story's part between them.
- The hard-conflict test (`_hard_conflict`) guards only the joins the model did not ask
  for: the `same_subject` join of a `new` claim and the hour-close merge of adjacent
  stories (case A). A hard conflict means both sides have a named interview guest, the
  guest sets are disjoint, and no key person or organization is shared once an
  organization that came in only as a guest's affiliation is left out. Subject wording
  never lifts or makes one.
- A claim naming a story that was merged away continues the survivor
  (`merged_into`). A refused claim starts a story named by the segment's own subject
  when the claim only repeated the target's title. A claim that met a closed story inside
  the gap records `continues_claim` on the new story.
- The `same_subject` join of a new story skips an open story in hard conflict with it.
- Introductions: after an interview is placed, the latest part of the hour that ends at
  or before it starts is checked. When it is a monologue of another story within the gap
  that names a guest (full name, or a last name of at least 3 letters), shares a key
  person or organization with the interview, or shares two content words with the
  interview's subject and titles, it joins the interview's story: its story merges into
  the interview's when it was its only part, otherwise the part moves when it scores
  higher against the interview than against its own story's other parts. A tombstoned
  story with other parts is left alone. `StoryRun.intro` counts `moved`, `merged` and
  `skipped`.
- Hour-close merges (`_merge_adjacent`): two final stories merge when they are adjacent
  (at most 30 s, nothing between) and share a key person or organization (case A), or
  when the later one's `continues_claim` names the earlier one inside the gap with
  nothing between (case B). Case A never crosses a hard conflict; case B is the model's
  explicit call and is trusted as an open-story `continues` is.
- Key-entity records carry `affiliation: true` for a guest's organization, parts carry
  the `keys` they contributed, and tombstones keep both and `continues_claim`. Documents
  written by 1.7.6 load unchanged: a missing flag counts as not an affiliation.
- `tests/test_story_eval.py` replays the validated hours (`tests/fixtures/eval/`)
  and checks the expected grouping and the story invariants.

### 1.8.1 — one conversation is one interview, and the card names the person (fix)

- `decide` joins an interview that starts within 5 s of the end of the one before it
  when the guests' speaker ids are the same on both sides, at least one host speaker is
  too, and a named guest is in both, even when a host has not spoken in the second part
  yet. A different guest voice, or no host in common, still splits.
- An interview does not settle while the interview straight after it (within 5 s), with
  one of its named guests' voices, has held fewer than `2 * settle_k` runs
  (`_waits_for_continuation`), so the run that finds the continuation can still join
  them.
- At hour close the adjacent-story merge (case A) also checks stories still open. A pair
  with an open story merges only when both have the same named guest: a running thread
  and the next piece stay apart.
- `live.card_renames`: when an hour speaker's name comes from a card (`own_turn`,
  `confirmed`) and the decided person is the one this hour minted for the person's current
  (spoken) name, a `rename_participant` renames it to the card, keeping the old name as
  an alias, before any title or summary is written. `hour.card_renamed` records it so a
  later run neither repeats it nor reads the old name back. A person that existed before
  the hour, a reviewer's decision, a card name that resolves to someone else, or a card
  that only adds a title or a middle name ("Rep. Darrell Issa") is left alone.
- `live.has_guest`: beside a named host, a participant with no name, person, affiliation
  or role is not a guest. `_reclassify_hostless` also reclassifies an interview minted
  `live` under `on_open`; the settle then archives it.
- The evaluation set adds `v1_griffin_cyber_monday` (the 18:00Z–20:00Z hours of
  2026-11-30).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `partition` |  | The tail partition as normalize-partition items, normally the names step's (merge-onscreen-names) output, at itemsPath. |
| `frames` |  | This run's frame readings (read-lower-thirds' frames), stored for later runs. Optional; the frames setting may name them instead. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `shadow` |  | Early rollout stages: the state is committed, no entity action was decided. Wire the acknowledgement here. |
| `live` |  | The state and its entity actions are committed; wire the apply steps here. |
| `skip` |  | Nothing to commit: another run already reached this head, or the hour is finalizing or final. Leave it unconnected to end the run. |
| `stories` |  | decide with storiesClose (a stories-only run the sweep re-drove for a source with no open hour): no hour was read; stories idle in wall time were closed and pending_actions holds the stories outbox's actions. Wire it to the stories-only summarize, materialize and ack steps. |
| `finalized` |  | ack: a normal finalize was acknowledged and the hour is final now. Wire it to validate-hour and the seal. post_close (1.7.0): the post-close entry was a normal finalize; wire validate-hour here. |
| `closed` |  | ack: the hour was closed without a model for a reason other than a stall (a finalize that kept failing, a silent hour) and is final now. Wire it to the seal step; validate-hour is skipped. |
| `done` |  | ack: acknowledged; the hour stays open. A stalled close is final but routes here: its timeline is still open, so it is not sealed. 1.5.0: a stories-only ack (storiesClose) always routes here; leave it unconnected. post_close (1.7.0): no validation is due. |
| `apply` |  | ack with deferFinal (1.7.0): the hour is finalizing and actions are still unapplied; pending_actions lists them. Wire the story summarize, materialize and ack steps here; that ack commits final and routes finalized or closed. |
| `output` |  | pending (1.7.0): the step's input (the prepare step's output) passed through unchanged, plus pending_actions. No routing; wire the run's parallel steps here. |
| `failure` |  | Emitted on a configuration error, a missing hour document, or a state store that cannot be reached; a revision conflict that keeps recurring is retried. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `mode` | Mode | `select` | config | `shadow` |  | shadow: reconcile into state only (the early rollout stages). decide: reconcile and emit the interview, link and lane writes. ack: acknowledge the applied actions. close_only: settle and close the hour without a partition (also chosen automatically when classify recorded a close). pending (1.7.0): claim the hour's pending actions for this run's summarize and materialize steps and pass the input through. post_close (1.7.0): the sweep's post-close run removes the hour's post_close entry and routes finalized when validate-hour is due. |
| `shadow` | Shadow | `boolean` | config | `false` |  | decide: true runs this step as shadow (no interview, link or lane write). Bind it to the package's shadow variable, which also drives collect-entities' resolveOnly. |
| `summarizeInterviews` | Summarize Interviews | `boolean` | config | `true` |  | decide: true (the default) emits one summarize_interview action for each interview that becomes final, which summarize-live-interview turns into a multi-sentence description and person sentences. false emits none and records summaryStatus skipped with summaryReason disabled. A close never emits one (summaryStatus not_run, summaryReason closed_without_model). |
| `transcript` | Transcript | `text` | config | `` |  | decide: the cues the partition prompt saw (the speaker step's transcript, a JSON list of {start_time, end_time, speaker_id, text}), from which each interview's guest start is computed. Blank computes none; unparsable computes none and counts LiveGuestStartUnavailable. |
| `liveStories` | Live Stories | `boolean` | config | `false` |  | decide: true assigns the interviews and monologues each run settles to the source's stories (never in shadow). Blank or false assigns none. |
| `storyMaxGapSeconds` | Story Gap (seconds) | `number (integer)` | config | `1200` |  | decide: a segment continues a story only within this time of the story's nearest part (300-7200). |
| `storyIdleSeconds` | Story Idle Timeout (seconds) | `number (integer)` | config | `1800` |  | decide: a story goes final when the source's settled media time (or, with no hour of the source open, the wall clock) passes its last part by this much (600-14400, never below Story Gap). |
| `storiesClose` | Stories-Only Run | `text` | config | `` |  | decide and ack: true for the stories-only run of a source with no open hour (classify's stories_close): decide reads no hour and routes stories; ack acknowledges only the stories document and routes done. |
| `closedReason` | Close Reason | `select` | config | `complete` |  | close_only: the reason recorded when the hour has no close request of its own. |
| `itemsPath` | Partition Path | `text` | config | `items` |  | Where the partition segments are in this step's input. |
| `partition` | Partition | `text` | config | `` |  | The partition segments as a value, instead of the input at Partition Path. Blank reads the input. |
| `headMs` | Head (ms) | `text` | config | `` |  | How far this run's transcript reaches, from the prepare step. |
| `finalize` | Finalize | `text` | config | `` |  | Whether this run settles the whole hour, from the prepare step. |
| `frames` | Frame Readings | `text` | config | `` |  | This run's frame readings, from read-lower-thirds. Blank reads frames from the inputs. |
| `framesPath` | Frames Path | `text` | config | `frames` |  | Where the frame readings are in the inputs when Frame Readings is blank. |
| `partitionAttempts` | Partition Attempts | `text` | config | `` |  | The partition guard's attempt count, reported and counted as LiveHourPartitionRetries. |
| `tailCutMs` | Bounded Tail Start (ms) | `text` | config | `` |  | decide (1.7.3): where live-hour-advance-prepare 1.6.0's bounded tail starts inside the oldest open segment (its tail_cut_ms). The partition's first part is joined back to that segment. Blank or null: the tail was read whole. |
| `settleK` | Settle After (runs) | `number (integer)` | config | `2` |  | A segment settles when the next one has held this many consecutive runs (one fewer when the model marked it ended). Blank keeps the hour's policy (2). |
| `provisional` | Create Interviews | `select` | config | `on_close` |  | on_close: an interview entity is created when its segment settles, as final. on_open: it is created at its start, live, and turned final at its close. |
| `minInterviewSpeakers` | Minimum Speakers | `number (integer)` | config | `2` |  | decide: an interview needs this many distinct speakers to become an entity. |
| `minInterviewSeconds` | Minimum Length (seconds) | `number (integer)` | config | `60` |  | decide: an interview needs to be this long to become an entity. |
| `speakers` | Speaker Mode | `text` | config | `` |  | decide / shadow: the speaker step's mode (voiceprint, model_hint or window). Blank keeps the hour's policy (window). |
| `voicePersistence` | Voiceprint Switch | `text` | config | `` |  | decide / shadow: the tenant's effective voiceprint switch from the speaker step (off, hour_only or persistent). Only persistent tags by voice and stores voiceprints. |
| `speakerMap` | Speaker Map | `text` | config | `` |  | decide / shadow (voiceprint): local speaker id -> hour speaker, recorded on the hour's speakers as their locals. |
| `speakerMerges` | Speaker Merges | `text` | config | `` |  | decide / shadow (voiceprint): hour speakers the speaker step merged, folded through the hour. |
| `voiceCandidates` | Voiceprint Candidates | `text` | config | `` |  | decide / shadow (persistent): each hour speaker's best voiceprints, from which those of a newly card-bound speaker are stored. |
| `voiceMatches` | Cross-Hour Matches | `text` | config | `` |  | decide / shadow (persistent): the match step's candidates per speaker; null when it did not run. |
| `partitionSpeakerMap` | Prompt Speaker Map | `text` | config | `` |  | decide / shadow (model_hint): the live prompt's answer (partition_guard's analysis) or its speaker_map list; the map is applied where it is one-to-one in a window. |
| `people` | Resolved People | `text` | config | `` |  | decide / shadow (persistent): case-folded name -> {entity_id} for this run's participants (collect-entities' lookup.person), so card-named speakers bind to their person. |
| `lookup` | Resolved Entities | `text` | config | `` |  | decide: collect-entities' lookup ({key: {name: {entity_id}}}; keys person, mentionedPerson, onScreenSpeaker, topic, organization, location and, 1.5.0, storyPerson, storyOrganization, storyLocation), the endpoints of the interview links and the story checks' key entities. Blank people reads its person bucket. |
| `speakerFaces` | Speaker Faces | `text` | config | `` |  | decide (1.6.0): assign-hour-faces' speaker_faces ({H: {faceId, globalFaceId, personId, basis, ratio, turns}}), the face the co-occurrence rule names for each hour speaker; null when the faces step did not run (the hour-faces document is read instead). |
| `facePeople` | Face People | `text` | config | `` |  | decide (1.6.0): assign-hour-faces' face_people ({F: {globalFaceId, personId, nameSource, label, basis}}), who each hour face is on screen; null when the faces step did not run (the hour-faces document is read instead). |
| `speakerAssignmentId` | Speaker Assignment ID | `text` | config | `` |  | decide (1.6.0): the speaker step's assignment id, under which the voice registry's labels and the reviewers' speaker decisions are read; blank uses the id the hour recorded last. |
| `policyRef` | Policy Reference | `text` | config | `live-hour-interviews` |  | decide (1.6.0): the authorizing policy on the evidence.conflict and evidence-agreement calls, recorded as faces/{value}@v1 (the faces steps' form). |
| `tagMinScore` | Voice Tag Floor | `number` | config | `0.85` |  | decide / shadow: mean similarity an unattended voice tag needs (safeguard 1). Stricter than the 0.8 proposal floor because a tag names someone without review. |
| `tagLead` | Lead Over Runner-Up | `number` | config | `0.05` |  | decide / shadow: how far the best person's mean similarity must lead the runner-up's (safeguard 2). |
| `proposalMinScore` | Proposal Floor | `number` | config | `0.8` |  | decide / shadow: mean similarity (with 2 votes) below which a candidate is not even proposed. |
| `storeMinSeconds` | Clean Audio To Store (s) | `number` | config | `2.0` |  | decide / shadow: clean audio a stored voiceprint needs; up to three per speaker, longest first. |
| `vectorIndexId` | Voiceprint Index Id | `text` | config | `vidx-audio-speaker-segment` |  | The index id voice evidence pointers name (vector_index_id). |
| `voiceRouteAlias` | Voiceprint Route | `text` | config | `audio-speaker-segment` |  | ack: the route alias unbound voiceprints are deleted through. |
| `applied` | Applied Actions | `text` | config | `` |  | ack: the ids (or {id} objects) of the actions the apply steps applied. Blank (1.1.0) reads it from the apply step's output, the step's input. |
| `summarizedActions` | Summarized Actions | `text` | config | `` |  | ack (1.7.4): the summarize step's actions (its pending_actions). Each applied summarize_interview whose result carries a title records it on that seq's segment, so the interview lane and later entity writes use the title made from the whole interview. Blank records none. |
| `failed` | Failed Actions | `text` | config | `` |  | ack: {id, status, code} of each action an apply step could not apply. Blank (1.1.0) reads it from the apply step's output, the step's input. |
| `deadLetterAfter` | Dead-Letter After | `number (integer)` | config | `3` |  | ack: attempts after which a failing action moves to outbox.failed and is never applied again. |
| `deferFinal` | Defer Final While Actions Are Pending | `boolean` | config | `false` |  | ack (1.7.0): a finalizing hour with unapplied actions stays finalizing and routes apply (wire the story summarize, materialize and ack steps there); that ack commits final. Off: 1.6.1's ack. |
| `claim` | Claim The Pending Actions | `boolean` | config | `true` |  | pending (1.7.2): off passes the step's input through with no claim and no state read (the window run's fork when a separate apply run claims and applies the actions). On (the default) claims them as 1.7.0 does. |
| `hourAssetId` | Hour Asset | `text` | config | `` |  | post_close: the hour whose post-close entry to remove; blank reads the hour document. pending and ack (1.7.2): the hour whose document to claim from or acknowledge, in its own state group; blank uses the run's group (a window run). Set it in a run grouped apart from the hour. |
| `sourceAssetId` | Source Asset | `text` | config | `` |  | post_close: the hour's source; blank reads the hour document. |
| `faultInjection` | Failure Injection | `json` | config | `[]` |  | Validation only, off when empty. A list of {point, hourAssetId or sourceAssetId, times} entries, each naming one hour asset or every hour of one live source. In shadow and decide this step hosts kill_after_readings (the run fails after the readings write and before the hour commit) and kill_after_decide (the run fails after the hour commit, before its actions are applied and acknowledged), each times times per hour (default 1). Points other steps host are checked and ignored; an unknown point fails the run. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.1` | 2026-12-16 | fix | Writes the participant's `role` onto its `has-participant` links (the interview's and the |
| `1.0.0` | 2026-11-30 | feature | Initial release. Folds a live hour's tail partition into interview, link, voice and lane |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
