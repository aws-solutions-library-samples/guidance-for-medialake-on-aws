# News Interview Lower-Third Pipeline (Content Routed)

The web-verified, content-routed lower-third consumer. It builds on the chain of the
[News Interview Lower-Third Pipeline](../news-interview-lower-third-pipeline/README.md) and
starts only once the Content Routing Pipeline has also classified the asset. Beyond that
chain it checks every name with AgentCore Web Search (`classify-entities-web`) between
merge-onscreen-names and Resolve Entities, and writes the programme's non-interview parts to
`lower_third_segment_lane` (default `editorial.segments`). Its own variables include
`lower_third_classifier_model_id` (default `anthropic.claude-haiku-5-5`),
`lower_third_partition_reasoning_effort` (default `medium`) and `lower_third_segment_lane`.
Install it through [News Persona Package](../../../packages/news-persona-package/README.md).

An asset with no lower-third frames still gets its interviews (see
[An asset with no lower-third frames](../news-interview-lower-third-pipeline/README.md#an-asset-with-no-lower-third-frames)).

**Re-runs.** The transcript partition is a model call, so two runs over one asset rarely put an
interview at the same time. A re-run reuses the interview whose window overlaps the new one by
more than half (materialize-entity-graph `root.matchWindow`): the interview keeps its id, takes
the new run's title, and its windowed asset links move to the new window. So do the timed
mentions of the parts of the programme that are not interviews.

**When it runs.** The trigger waits for all four conditions, in any order: the
`proxy/viewing` video, the registered `text/transcript`, the `speech.diarization` namespace,
and a Content Routing decision, bound at import, whose `editorialDomain` is in
`lower_third_routed_editorial_domains` (default `[news]`). Content Routing and native
diarization both start on the asset's analysis WAV; routing usually lands first, and the
trigger simply waits for the rest. An asset that never gets routed, or is routed to a domain
outside the list, never starts this pipeline, and nothing fails. If its routing later
changes to a listed domain, the newer routing version qualifies it and the pipeline starts.

## Interview and person descriptions (4.1.0)

From 4.1.0 a summary step (`n_summarize`,
[summarize-interview-segments](../../../../nodes/summarize-interview-segments/README.md))
runs between `merge-onscreen-names` and `collect-entities`. It sends each interview's own
cues to `interview-summary-live-prompt`, the prompt the live chain uses, and writes on the
item a description of two to four sentences and one sentence on each named participant.
The interview is minted with that description and `summaryStatus`, and a new participant
person with that sentence as its description. A skipped summary keeps the partition's
`boundary_reason` and the participant's stated role and affiliation.
`lower_third_interview_summaries: false` turns the call off. An unverified name's spelling
note is kept as `nameReviewNote`, not as the person's description.

## Re-running on a processed asset (4.2.0)

Re-running the pipeline on an asset it already processed updates what the earlier run made
(`materialize-entity-graph` 1.9.0):

- An interview is found by its external id, or, when a re-run moved its start, by its window
  on the asset (`matchOverlapping` on `contains-interview`), so no second interview is minted.
- An existing interview gets the run's accepted summary through the governed write on
  `entity.interview`. A skipped summary leaves it as it is (`rewriteWhen`).
- Each participant gets their sentence as their person description when they have none or a
  pipeline wrote the one they have; a user's edit is kept (`describeTargetPath`).
- A moved `contains-interview` link is replaced instead of failing with `SCHEMA-024`.

## A re-run replaces what it wrote (4.3.0)

On `materialize-entity-graph` 1.10.0:

- The asset → participant link replaces the earlier link to the same person over the same
  interview window (`replaceOverlapping`), so a person's appearances no longer multiply with
  each re-run. A re-run also clears the copies earlier re-runs left.
- A participant whose name the model normalised (`name_spelling_corrected`) keeps the
  `nameReviewNote` review flag when their description is replaced.
- The summary and descriptions a re-run writes onto existing interviews and people carry the
  run's contributions, so their metadata versions credit the summary prompt.

## A moved or re-resolved participant is replaced (4.4.0)

On `materialize-entity-graph` 1.11.0:

- The appearance is replaced also when the interview's window moved: 1.10.0's link cache hid
  the earlier appearance on exactly that run. An earlier appearance inside the window of an
  interview that grew over a neighbour is replaced too, unless it is in another interview's
  window (`containedExceptWindowsOf`).
- A participant an earlier run linked and this run resolved to a different person is removed
  from the interview, with their appearance over its window (`replaceUnplanned`). A
  participant a person added is kept, and nothing is removed when a participant went
  unresolved.

## A shrunk or split interview replaces the wider appearance (4.5.0)

On `materialize-entity-graph` 1.12.0, a re-run whose interview shrank, or was split in two,
removes the person's earlier pipeline-made appearance whose window contains the interview's
new window. 4.4.0 kept it, so the person kept an appearance over a window no interview has.
An appearance in another interview's window, or one a person added, is kept.

## A speaker a re-run leaves unnamed keeps its person (4.6.0)

On `materialize-entity-graph` 1.13.0, a re-run that names nobody for a diarized speaker keeps
the participant an earlier run identified for that speaker (`replaceUnplanned.keepUnclaimed:
speakerId`), with the person's appearance. 4.5.0 removed that person from every interview on
the asset when one lower-third read missed a two-name card. A run that names a different person
for the speaker still replaces the old one. An earlier pipeline-made appearance whose window
contains the interview's window and is no interview's window is removed for every person
(`replaceUnplanned.orphanWindowsOf: contains-interview`), not only the ones the run names again.

## One person per name, the lane's participants and the completion marker (4.7.0)

Three changes, all for the person faces pipeline that starts after this one (person-faces
spec):

- **One person per name in a run.** `n_collect_entities` moves to `collect-entities` 1.4.0,
  so a participant, a mention and an on-screen speaker of one name are one person. Every
  person spec mints by `{entityTypeId}:{assetId}:{normalizedName}`, so a concurrent or
  repeated run of the asset converges on the person it made.
- **Pipeline state.** `collect-entities` 1.3.0 and later keep the `names` pipeline-state
  slot, and the validator refuses such a node in a pipeline without `settings.state`
  (PIPE_050; PIPE_037 before the third main merge). 4.7.0 declares `settings.state`
  (epoch 1, 8 partitions, grouped by
  `{{trigger.subject.assetId}}`, the pipeline scope kept 7 days) and maps the slot with
  `state_documents: {names: names}`. The asset is the names group, so a re-run of an asset
  reuses its earlier names.
- **Write order.** Up to 4.6.0 the `editorial.interviews` lane hung off the first partition
  (`n_normalize_partition`), so it was written before the on-screen names were merged and
  before the entity graph, and its rows carried no name-card fields. 4.7.0 writes the lane
  from `n_lane_project`, a second `normalize-partition` 1.4.0 over `n_merge_onscreen`'s
  analysis with `payloadPaths: {participants: participants}`, so each interview row carries
  `participants` (`speaker_id`, `name`, `name_on_screen`, `name_on_screen_origin`). The lane
  needs `interview-segment-schema` 1.2.0. `n_lane_project` is the writer's only upstream:
  an earlier edge from `n_merge_onscreen` to `n_interview_segments` made the writer take its
  rows from that step instead (a node's `inputs.data` is its first upstream), so the rows
  carried only `label`. The validator now refuses a lane writer whose rows could come from
  two steps (PIPE_052). The last step, `n_faces_handoff`
  (`update-asset-metadata` 3.1.0), joins the lane write and the entity graph (`n_map_items`)
  and writes the asset namespace `editorial.interviews-committed`
  `{producer, pipelineVersion}`. Its event means the asset's interviews, participants and
  lane are all written, which is when the person faces pipeline may start.

## Placeholder partitions (4.8.0)

At reasoning effort low the partition (`n_analyze_collect`) sometimes answered with the
smallest object its contract allowed: one short segment with `"x"` in every field. Up to
4.7.0 `normalize-partition` accepted it and the run succeeded with no interview written.

- `dialogue-interview-extraction-prompt` 1.0.1 refuses the stub in its contract
  (12-character `hh:mm:ss.sss` times, `subject` at least 3 characters, `boundary_reason` at
  least 6), so the Models Service repairs it inside the same job.
- `n_partition_guard` ([guard-partition-output](../../../../nodes/guard-partition-output/README.md)
  1.1.0) runs between `n_analyze_collect` and `n_normalize_partition`. A partition with no
  segments, an unparseable or reversed time, or under half the transcript covered is re-sent
  as a queued Models Service job, up to twice, at reasoning effort `high` (the first answer
  stays at `low`). The settings are fixed in the body: `retryOnDegenerate: true`,
  `maxRetries: 2`, `minCoverageFraction: 0.5`.
- A partition that is still a placeholder after the retries fails the run at
  `partition_guard` with the reasons, so the failure shows in the execution list instead of
  a success that wrote nothing.

## Which content it runs on

The routing condition carries a `where` predicate:

```json
{"field": "editorialDomain", "op": "in", "values": "${lower_third_routed_editorial_domains}"}
```

The trigger reads the routing decision's production values and counts the condition only
while the predicate holds. The predicate ops are the same as `metadata-trigger`'s. The
default is `[news]`; widen the variable, for example to `[news, factual]`, to run the
lower-third chain on more content. Each run costs a Claude Sonnet chain, so the default
keeps it to news.

## How the routing namespace is named

The routing condition's namespace is `analysis.content-routing`, the name the Content
Routing schema's block claims and the name the Content Routing Pipeline writes under. The
metadata event carries that name and the trigger compares it exactly, so the producer and
this consumer match on any deployment with no manual step. It is not a `{{ref:...}}`: a
ref resolves to the schema's block id, and a block id is not a namespace.

Nothing is written there unless routing is installed, so this pipeline installs through
[News Persona Package](../../../packages/news-persona-package/README.md). That package
carries Content Routing itself (the schema under the logical id `schema.content.routing`,
both prompts and the Content Routing Pipeline), so routing always runs and this pipeline
always gets its input:

- **Content Routing Suite already installed:** the import adopts its schema and pipeline.
- **Content Routing Suite installed later:** it adopts the package's copies.
- A tenant has one Content Routing schema and pipeline however many packages use them.
  Uninstalling one package keeps them while the other still uses them.

News Persona Package installs this pipeline as its only lower-third consumer. If a tenant
also has News Interview Lower-Third Pipeline (the unrouted one) from elsewhere, disable one
of them (`POST /pipelines/{id}/disable`): with both enabled, both start on every asset this
one accepts, which doubles the model cost and can create twin interviews (interviews are
keyed by asset and start time). Both write the same lane.

**Merge reviews.** Resolve Entities opens one `identity_merge` review per pair of people it could not tell apart, waiting in the Identity queue until a member claims it. `person_merge_review_queue_id` (optional) picks another queue.

Since 1.1.0 the pipeline writes each participant's stated `role` (free text, such as a job title) onto its `has-participant` links, next to `speakerId` and `nameSource`. A participant the extraction gave no role writes nothing. It needs Participants 2.0.0 (`role` replaced the `participantRole` enum), which the packages that install the pipeline floor.
