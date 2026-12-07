# Summarize Live Interview

`summarize-live-interview` · latest **1.0.0** · runs as `lambda`

> Writes the description of each live interview that becomes final and the summary of each live story that gains a part or goes final, and proposes possibly-same-story links.

Writes the description of each live interview that became final in a run, with one model
call per interview, and puts it into the outbox actions so the interview is minted or
closed with the full text. Place it between the voice store step and
`materialize-entity-graph` in `live-hour-interviews-incremental`.

A live interview's description used to be the partition's `boundary_reason`: one short
clause, because the partition prompt keeps its prose short so the answer covers the whole
tail. This node is the separate summary step (option 2). It runs only for
interviews that became final (settle or finalize), never on the unsettled tail, and a
forced close without a model does not reach it.

- **Input.** `reconcile-live-partition` emits one `summarize_interview` action per
  interview that became final, with a `request`: subject, boundary reason, start and end,
  the parts with the ad breaks cut out, participants (with their person ids), the hour's
  speakers, organizations, topics and locations. `actions` is normally
  `{{nodes.decide.output.pending_actions}}` and `transcript` the hour speakers step's
  transcript.
- **The call.** The node keeps the transcript cues that overlap the interview's parts,
  labels each speaker `Name (role, affiliation)` or `Unidentified speaker H_k`, cuts the
  middle past `maxTranscriptChars` (with a marker cue), and calls the summary prompt
  (`interview-summary-live-prompt`). Every interview's job is submitted before any is
  polled, so several interviews cost about one job's latency.
- **Checks and retry.** An answer is rejected when it breaks the prompt's contract, is
  not two to four sentences, repeats the subject or boundary reason, carries placeholder
  text (`TODO`, `N/A`, `lorem`, a bare `...`, `[...]` or `<...>` marks, "no summary"), or
  leaves a named participant without a sentence. A rejected answer is asked again at
  `retryReasoningEffort` (default `high`), up to `maxRetries` (default 1), within
  `budgetSeconds`. Only the accepted call is recorded as the step's model invocation.
- **Output.** `pending_actions`: the actions, with the same-seq `upsert_interview` or
  `close_interview` carrying the description and `summaryStatus`/`summaryReason`, and
  the `summarize_interview` action carrying `result` (`status`, `reason`, `description`,
  `persons` `[{personId, name, summary}]`, `contribution`, `attempts`, `latencyMs`,
  `usage`, `cached`) for `materialize-entity-graph` to apply. `summaries`: the run's
  counts.
- **Never fatal.** No cue of the interview in the transcript (`transcript_unavailable`),
  a failed or late job (`model_error`), an answer still rejected (`summary_rejected`) or
  `enabled` off (`disabled`) gives `status: skipped`; the interview keeps its short
  description and records why. Only a bad configuration fails the step.
- **Replay.** Accepted summaries are cached in the pipeline-state slot `summaries`, by
  mint key, so a replayed action reuses its summary without a second call.
- **Provenance.** `lineage.outputPolicy` is `append`: the step's own model call joins the
  contributions of the steps before it, so the interview minted downstream in the same
  run credits the summary prompt and model as well as the partition's. Each result also
  carries its `contribution` for the governed metadata write, and a summarized result
  puts it on the same-seq upsert or close as `contributions`, because that write is the
  version that first holds the description.

Each interview is logged as `LIVE_INTERVIEW_SUMMARY` with its mint key, status, reason,
attempts, latency and token counts.

### 1.0.1: the summary prompt caches nothing

1.0.1 goes with `interview-summary-live-prompt` 1.0.1, which turns prompt caching off. Each
interview is one call and no later call reads a cached prefix back, so with 1.0.0's prompt
every summary paid the cache-write rate on its whole input. With 1.0.1's the input is
reported as `inputTokens`. The node's behaviour, parameters and outputs are 1.0.0's; it
still counts `cacheReadTokens` and `cacheWriteTokens` for a tenant prompt that caches.

### 1.1.0: story summaries and cross-source proposals

Live. `reconcile-live-partition` 1.5.0 groups a live source's interviews and
monologues into stories and emits one `summarize_story` action for each story that gained a
part or went final in the run, after the story's metadata action. This node handles them
after every `summarize_interview` in the batch.

- **The call.** One call per story to `storyPrompt`
  ([Story Summary (Live)](../../templates/resources/prompts/story-summary-live-prompt/README.md),
  every segment `cacheable: false`), slots `title`, `parts` and `key_entities`. The newest
  40 parts go in full (`kind`, `startAt`, `name`, `guests`, `summary`, `excerpt`), earlier
  ones as `{kind, startAt, name}`. A part whose summary is empty takes the description this
  batch just wrote for its interview (`partMintKey`), so a story that gains an interview is
  summarized with that interview's own summary. The same submit-then-poll, `maxRetries` at
  `retryReasoningEffort` and `budgetSeconds` apply; the budget is shared by the interview and
  story calls of the step.
- **Checks.** The answer is `{summary}`, two to five sentences, 80 to 1,200 characters, not a
  restatement of the title, no placeholder text, and no person the parts and key entities do
  not name. The last check is a folded token match on runs of capitalised words, best
  effort: titles and sentence openers are stripped from the front ("President Trump" passes
  on "Trump"), and a run with an organisation or place word ("Wall Street", "Federal
  Reserve") is not checked.
- **Result and cache.** The `summarize_story` action gets `result` (`status`, `reason`,
  `summary`, `contribution`, `attempts`, `latencyMs`, `usage`, `cached`), which
  [Materialize Entity Graph](../materialize-entity-graph/README.md) 1.8.0 writes into the
  story's `entity.story` block. Accepted summaries are cached in `summaries` of the story's
  SOURCE group (group = `sourceAssetId`) by `{storyMintKey}:{part count}:{final}`, so a
  replay of the same story state makes no call, in this hour's run, another hour's run of
  the source or the stories-only run, and a new part, or going final, makes a new one. A
  cache write that loses every conflict retry is logged and skipped.
- **Write-back**. The source's `stories` document (slot `stories`,
  `read_write`, group = `sourceAssetId`) gets the story's `summary`, `summary_status`,
  `summary_reason` and `summary_part_count`, and every part with a summarized interview's
  mint key gets its description, cut to 400 characters. The document's schema and every
  other key are kept. A write-back that loses every conflict retry, or meets the document's
  size limit, is logged as `LiveStorySummaryWriteBackSkipped` (also an embedded metric) and
  the step goes on: the next run's block carries what was written.
- **Proposals**. Each summarized story's summary is searched with
  `GET /entities/search/semantic?q=…&k=10&entityType=story` through the Entity Service
  (`ENTITY_SERVICE_URL`, else `ASSET_SERVICE_URL`). A hit other than the story itself that
  scores at least `storyMatchMinScore` (default 0.90, provisional), is not merged, lies
  within 24 hours of the story, shares at least two `keyEntityIds` with it, and comes from
  another source (`cross_source`) or from the same source and is final
  (`resumed_after_idle`), becomes a `set_links` `possibly-same-story` action, newer story to
  older, `skipIfEitherDirection: true`, id `p-{sha256(storyMintKey)[:8]}-{sha256(candidateId)[:8]}`,
  depending on the summary action. At most three per story, highest score first, appended to
  `pending_actions`. They are best effort: `ack` ignores `p-` ids, and the next summary of
  the story repeats the search. A search that fails logs `LiveStoryMatchUnavailable` and
  proposes nothing.
- **Off.** `storySummaries` false skips every story summary with reason `disabled` (the story
  keeps its summary) and searches nothing. The interview summaries are 1.0.1's.

`summaries` gains `stories_requested`, `stories_summarized`, `stories_skipped`,
`stories_cached` and `story_proposals`; each story is logged as `LIVE_STORY_SUMMARY`.

### 1.1.1: the story summary cache is pruned

1.1.0 never removed an entry from the `summaries` cache of a story's source group, so the
document of a source that runs for days grew by one entry per story state. 1.1.1 prunes it
on every write (`summary.merge_story_cache`): writing a story's entry drops that story's
other entries, since an older part count is never asked for again, and a final story's entry
goes 30 minutes (`STORY_CACHE_FINAL_KEEP_SECONDS`, idle timeout) after it was
written. Each story entry records `cachedAt` (epoch seconds), which is not copied onto a
cached result. A final entry 1.1.0 wrote has no `cachedAt` and goes on the source's next
write; a live one stays until its story's next entry replaces it. The hour group's interview
cache and everything else are 1.1.0's.

### 1.2.0 — concurrent stories, embedded cues and canonical names (feature)

Interview jobs and the story jobs that do not need this batch's interview descriptions
are submitted at once and polled together; a story with a part that is one of the
batch's interviews still waits. `cues_for` reads a `summarize_interview` action's own
`cues` (reconcile-live-partition 1.7.0 embeds them) in place of `transcript`. An accepted
answer has each participant's `variants` replaced by the request's `name`. `actions` may
be a list of candidate lists, the first list winning (`[ack's, decide's]`).

### 1.3.0 — no summary skipped for length, and titles from the whole interview (feature)

- An interview answer refused only for `too_many_sentences` (or the
  `description_too_long` that comes with it) is cut to its first four sentences and
  accepted when nothing else is wrong (`summary.trimmed_answer`). A story summary is cut
  to five the same way (`summary.trimmed_story_answer`). Users no longer see "No summary
  was written" for an answer that was only too long.
- With [Interview Summary And Title (Live)](../../templates/resources/prompts/interview-summary-titled-live-prompt/README.md)
  the answer may carry a `title` written from the whole interview. A usable one
  (`summary.title_of`: 10 to 120 characters, not all capitals, no placeholder) is put on
  the result with people's names in their resolved spelling, names the interview's
  `upsert_interview`, and lets [Materialize Entity Graph](../materialize-entity-graph/README.md)
  1.16.0 rename an interview minted under the partition's subject. An answer without a
  title keeps the interview's name; everything else is judged as before.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` *(required)* |  | The step before it in the live chain (normally the voice store step). Its pending_actions are read only when the actions setting is blank. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `summarized` |  | The outbox actions with every summarize_interview and summarize_story action's result applied, any possibly-same-story proposals appended, and the counts of this run's summaries. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `enabled` | Summarize Interviews | `boolean` | config | `true` |  | Off: no model call; every summarize_interview action is skipped with reason disabled and the interview keeps its short description. |
| `storySummaries` | Summarize Stories | `boolean` | config | `true` |  | 1.1.0. Off: no story summary call; every summarize_story action is skipped with reason disabled, the story keeps its summary, and no cross-source proposal is searched for. |
| `actions` | Actions | `text` | config | `` |  | The outbox actions as a value, normally the decide step's pending_actions. Blank reads the input's pending_actions. 1.2.0: may be a list of candidate lists ([ack's, decide's]); the first that is a list is used. |
| `transcript` | Transcript | `text` | config | `` |  | The tail's cues as JSON ({start_time, end_time, speaker_id, text}, hh:mm:ss.sss from the hour's start), normally the hour speakers step's transcript. An interview with no cue in it is skipped with reason transcript_unavailable. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "alias": "latest"}` |  | The summary prompt, normally Interview Summary (Live) (interview-summary-live-prompt). |
| `storyPrompt` | Story Prompt | `prompt_reference` | config | `{"promptId": "", "alias": "latest"}` |  | 1.1.0: the story summary prompt, normally Story Summary (Live) (story-summary-live-prompt), whose segments cache nothing. Required when a batch carries a summarize_story action and Summarize Stories is on. |
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | The model the summary calls. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `16000` |  | Passed as input.maxTokens. It bounds reasoning and the answer together; 0 lets the provider decide. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `medium` |  | The first attempt's reasoning effort, sent as input.reasoning.effort; None sends no reasoning setting. |
| `retryReasoningEffort` | Retry Reasoning Effort | `select` | config | `high` |  | The reasoning effort a rejected answer is asked again with. Only a rejected answer pays for it. |
| `maxRetries` | Maximum Retries | `number (integer)` | config | `1` |  | How many times a rejected answer is asked again before the interview is skipped with reason summary_rejected. |
| `maxTranscriptChars` | Max Transcript Characters | `number (integer)` | config | `120000` |  | The most transcript JSON sent per interview. Past it the middle of the interview is cut and a marker cue says how many cues are left out. |
| `budgetSeconds` | Time Budget (seconds) | `number` | config | `600` |  | Wall-clock time for every summary job and retry together. A job still running when it ends is skipped with reason model_error. |
| `storyMatchMinScore` | Story Match Minimum Score | `number` | config | `0.9` |  | 1.1.0: the lowest semantic search score a story of another source (or a final story of the same source) needs to be proposed as possibly the same story. Provisional until measured on a deployment; a candidate must also lie within 24 hours and share at least two key entities. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes the description of each live interview that becomes final and the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
