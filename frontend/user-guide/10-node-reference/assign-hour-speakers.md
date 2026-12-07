# Assign Hour Speakers

`assign-hour-speakers` · latest **1.0.0** · runs as `lambda`

> Gives a live hour's window-local speakers one id per voice across the hour, resolves them to tenant-wide global speakers when voiceprints are persistent, and writes its speaker-turns lane by range.

The speaker steps of `live-hour-interviews-incremental`. Transcribe numbers each window's
speakers from `spk_0`, so a live hour's transcript ids (`w03_spk_1`) mean something only
inside one window. This node gives every voice one id over the hour (an hour speaker, `H1`,
`H2`, …) before the hour's tail is partitioned, and from 1.1.0 resolves those voices to
tenant-wide global speakers (`vs_{n}`) and writes the hour's `audio.speaker-turns` lane.
One node runs four steps of the chain (three in 1.0.0).

### Steps

- **`plan`** reads the tenant's voiceprint switch (`GET /entities/settings/voiceprints`, its
  `effective` value) and picks the mode: `off` gives `model_hint`, `hour_only` and
  `persistent` give `voiceprint`. `speakers` may pin a mode but never above the switch. A
  failed read fails the step; it is never read as `off`. In `voiceprint` mode with new
  speech it lists the new stretch's cues as utterances timed from the stretch's start and
  routes `voice`; otherwise `direct`.
- **`assign`** maps every local speaker of the tail to an hour speaker and relabels the
  prompt's transcript, the frame rows and the earlier frame readings:
  - `voiceprint`: a new local speaker's centroid (mean of its clean sentence voiceprints)
    is compared with the hour speakers' centroids, cosine at `similarityThreshold` (0.6).
    Two speakers of one window are never one hour speaker. A match moves the centroid as
    a running mean; no match mints a new hour speaker. Two hour speakers whose centroids
    reach `mergeThreshold` (0.75) and that never spoke in one window merge, the higher id
    into the lower (`merges`). A pair the hour document already knows to be two people
    (card or confirmed names that differ, or different bound persons) is never merged by
    voice: it is reported in `refused_merges` and both speakers stay. The centroids, the locals map and each speaker's three
    longest clean voiceprints (at least `storeMinSeconds`, 2 s) are this step's state:
    sensitive, kept to its 2-day TTL.
  - `model_hint`: the locals the reconcile step recorded in `hour.speakers` relabel the
    older windows, and the prompt's `hour_speakers` carries `hour_speaker` ids, names and
    recent lines so the live prompt can return a `speaker_map` for the new window. Under
    the switch `off` the step's state is deleted, because off keeps nothing.
  - `window`: the transcript as it is.

  With the switch `persistent` it also outputs `voice_candidates` (each speaker's best
  voiceprints with the key `store-embeddings` builds, `{hour}#seg:{start}-{end}#opt:speaker`)
  and routes `match` when an untagged speaker has three to match; otherwise `done`.
- **`match`** queries the speaker voiceprint route (`audio-speaker-segment`, tenant-scoped
  by the route) with each probe sentence, drops this hour's own vectors and hits under
  `minScore` (0.8), and resolves each hit's key to the person whose `voice` evidence holds
  it (`GET /entities/by-evidence`, once per key). A vector nobody holds never votes, and
  votes are counted per person: `matches` lists per speaker the candidates with votes and
  mean similarity. The reconcile step applies the safeguards and decides tags and
  proposals; this step names nobody.

- **`turns`** (1.1.0) writes the hour's `audio.speaker-turns` lane by range. It reads the
  hour's transcript and the existing turn rows (both ranged, `[0, head)`; the head is
  prepare's `head_ms`, else classify's on the close route, else the hour document's end),
  maps each cue's local id to its final speaker (voiceprint: `speaker_map`; model_hint:
  the hour's joins; window: the local itself; non-voiceprint keys are numbered in this
  step's own state, never reused), groups consecutive cues into turns and names each turn:
  a confirmation (`human`), the speaker's own name card (`name_card`), the speaker's global
  cluster bound to a person or voice tag (`voice_match`), a spoken name
  (`transcript_inference`, written as `speakerName` and never with a `personId`), else
  nothing. A person that is deleted or erased drops the person and the name. Under
  `persistent` it first binds resolved speakers' clusters to their card persons
  (`POST /entities/voices/bind`), and it reads who each speaker is now once per run
  (`GET /entities/voices/labels`; a failure routes `skip` with `entity_check_degraded`).
  It then compares the rows with the lane and routes `write` with the slice from the first
  changed row (`items`, `slice_start_seconds`, `slice_end_seconds`), or `skip` with
  `no_change`, `no_rows`, `no_range`, `no_speaker_map` or `shadow`. With no `speaker_map`
  (the close route) it recomputes only the names of the existing rows. It never writes
  `audio.transcript`, the pipeline's own trigger.

#### Global speakers (1.1.0)

Under the switch `persistent` the `assign` step resolves the hour's speakers against the
tenant voice registry (`POST /entities/voices/resolve`) when a speaker has 3
clean sentences and 6 s of speech and no global id, a resolved speaker grew by 3 sentences,
two resolved speakers newly share a window, an in-hour merge involves a resolved speaker,
or the hour finalizes. Every hour speaker is listed with its window ordinals so the
registry never puts two voices heard in one window into one cluster. The state keeps an
`assignment_id`, so an `H` reused after a reset is a different voice to the registry, and
a new state's numbering starts above the hour's highest `H`. `global_speakers` and
`assignment_id` are output every run. A failed call is retried once after 1–2 s, then
logged with `metric: LiveHourVoiceRegistryDegraded` and `global_degraded: true`; the
previous answer stands and the run goes on.

`voice-index-match` is not used for the match: it votes per indexed (asset, speaker) and
returns no vector keys, so it cannot count per person.

### Routes

`voice` / `direct` (plan), `write` / `skip` (turns, 1.1.0). From 1.3.0 `assign`, `match`
and `relabel` return on `output` with no routing; 1.2.0 routed `match` / `done` (assign)
and `done` (match).

### Versions

- **1.3.0**: `assign` and `match` return on `output` with no routing key (the value 1.2.0
  routed stays in the data as `route` and `reason`), so `live-hour-interviews-incremental`
  1.8.0 runs them inside parallel branches. `match` with no probes returns at once, and
  makes its index queries, evidence lookups and person reads 8 at a time, keeping probe
  order and the vote. New step `relabel` (`rows`, `speakerMap`, `speakerMerges`) maps frame
  readings' window speaker ids to hour speakers, so the frame reads run beside the
  voiceprint chain. A 1.2.0 wiring on `match` / `done` moves to `output`.
- **1.2.0** (person-faces): the turns vocabulary gains the face name sources
  `face_match` (a speaker named through the on-screen face under the co-occurrence rule)
  and `voice_face_match` (voice and face agree), each mapped to itself. Phase 3 (amended before its first deploy): a turn row takes its `personId` (merges followed; a
  deleted or erased person drops the person and the name) and `nameSource` from the hour's
  decision, `hour.speakers[H].decided`, which `reconcile-live-partition` 1.6.0 writes from
  one precedence over the human, the card, the voice cluster, the face, the voice tag and
  the spoken name. A decision without a person keeps a card, a confirmation or a spoken
  name as `speakerName`; a biometric one names nobody. An hour written before 1.6.0 keeps
  the 1.1.0 rules. The labels read also asks for the decided persons. Used by
  `live-hour-interviews-incremental` 1.7.0.
- **1.1.0**: global speakers and the live speaker-turns lane (decision D17–).
- **1.0.0**: first version.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | plan: the prepare step's output; assign: the plan step (direct) or the voiceprint collect step (voice); match and relabel: the assign step; turns: the materialize step. Every value the step reads is wired as a setting. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `voice` |  | plan: voiceprint mode with new speech; wire the stretch's audio staging and the voiceprint steps here. |
| `direct` |  | plan: model_hint or window mode, or no new speech; wire the assign step here. |
| `write` |  | turns: the speaker-turns lane changed; wire update-asset-metadata (segments grain, audio.speaker-turns, itemsSourcePath items, the slice) here. |
| `skip` |  | turns: nothing to write (no change, shadow, no range, or a degraded entity check); wire the next step here. |
| `output` |  | assign, match and relabel (1.3.0): the step's result, with no routing, so each step can sit inside a parallel branch. Wire the next step here. |
| `failure` |  | Emitted on a configuration error, a voiceprint that names no planned utterance, a missing hour document, or a refusal from the entities or indexes service, or a failed lane read; 5xx and 429 are retried. Voice registry and labels failures never fail the step. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `step` | Step | `select` | config | `assign` |  | plan: read the tenant's voiceprint switch, pick the mode, list the new stretch's utterances. assign: map local speakers to hour speakers and relabel the tail. match: match untagged hour speakers across hours. relabel: map the frame readings' window speaker ids to hour speakers. turns: write the hour's speaker-turns lane by range. |
| `speakers` | Speaker Mode | `select` | config | `auto` |  | plan: auto (default) follows the tenant switch: off gives model_hint, hour_only and persistent give voiceprint. A pinned mode never exceeds the switch: voiceprint under off runs model_hint. |
| `hourAssetId` | Hour Asset | `text` | config | `` |  | The derived hour asset. |
| `transcript` | Tail Transcript | `text` | config | `` |  | plan and assign: the prepare step's prompt cues (JSON). |
| `fromMs` | Stretch Start (ms) | `text` | config | `` |  | plan: where the new stretch starts. |
| `toMs` | Stretch End (ms) | `text` | config | `` |  | plan: where the new stretch ends. |
| `maxUtterances` | Most Utterances | `number (integer)` | config | `200` |  | plan: most utterances one run voiceprints (the model's request takes 200); the longest are kept. |
| `mode` | Mode | `text` | config | `` |  | assign: the plan step's mode; turns: the assign step's mode (null on the close route, where the last recorded mode is used). |
| `voicePersistence` | Voiceprint Switch | `text` | config | `` |  | assign and turns: the plan step's voice_persistence (the registry is called only under persistent). |
| `utterances` | Utterances | `text` | config | `` |  | assign: the plan step's utterances, to attribute each voiceprint by id. |
| `embeddings` | Voiceprints | `text` | config | `` |  | assign: voice-embed's embeddings_artifact; null when the voiceprint steps did not run. |
| `segments` | Frame Rows | `text` | config | `` |  | assign: the prepare step's tail rows, relabelled for the frame selection. |
| `priorReadings` | Earlier Readings | `text` | config | `` |  | assign: the prepare step's earlier frame readings, relabelled. |
| `hourSpeakers` | Hour Speakers Slot | `text` | config | `` |  | assign: the prepare step's hour_speakers slot, passed on in voiceprint and window mode. |
| `similarityThreshold` | Same Voice (in the hour) | `number` | config | `0.6` |  | assign: cosine similarity at which a new local speaker is an existing hour speaker (link-speakers-by-voiceprint's default). |
| `mergeThreshold` | Merge Two Hour Speakers | `number` | config | `0.75` |  | assign: cosine similarity at which two hour speakers that never spoke in one window merge. |
| `storeMinSeconds` | Clean Audio To Keep (s) | `number` | config | `2.0` |  | assign: clean audio a voiceprint needs to be one of a speaker's best (what may be stored and matched). |
| `policyRef` | Policy | `text` | config | `live-hour-interviews` |  | assign and turns: the policyRef the voice registry calls are authorized by. |
| `sourceAssetId` | Source Asset | `text` | config | `` |  | assign: the live source asset (the registry's asset pointer). |
| `finalize` | Finalize | `text` | config | `` |  | assign: the run finalizes the hour, so every speaker is resolved once more. |
| `speakerMap` | Speaker Map | `text` | config | `` |  | turns: the assign step's speaker_map; null on the close route (a names-only pass). relabel: the assign step's speaker_map. |
| `rows` | Rows To Relabel | `text` | config | `` |  | relabel: the rows to relabel; blank reads the step's input's frames (wire read-lower-thirds' frames output as the input). Each row's speaker_id is mapped to its hour speaker. |
| `speakerMerges` | Speaker Merges | `text` | config | `` |  | relabel: the assign step's merges; a merged speaker's rows take the speaker it merged into, as assign relabels the tail. |
| `globalSpeakers` | Global Speakers | `text` | config | `` |  | turns: the assign step's global_speakers. |
| `assignmentId` | Assignment | `text` | config | `` |  | turns: the assign step's assignment_id. |
| `headMs` | Head (ms) | `text` | config | `` |  | turns: the prepare step's head_ms, the end of the range to write. |
| `closeHeadMs` | Close Head (ms) | `text` | config | `` |  | turns: the classify step's head_ms, used on the close route when prepare did not run. |
| `closeHourEndMs` | Close Hour End (ms) | `text` | config | `` |  | turns: the classify step's hour_end_ms (informational; the hour document's hour_end_ms is the fallback range). |
| `shadow` | Shadow | `boolean` | config | `false` |  | turns: a shadow install writes no lanes, so the step skips. |
| `probes` | Probes | `text` | config | `` |  | match: the assign step's probes. |
| `routeAlias` | Voiceprint Route | `text` | config | `audio-speaker-segment` |  | match: the speaker voiceprint route alias. |
| `vectorIndexId` | Voiceprint Index Id | `text` | config | `vidx-audio-speaker-segment` |  | match: the index id voice evidence pointers name (vector_index_id). |
| `k` | Neighbours Per Sentence | `number (integer)` | config | `25` |  | match: neighbours fetched per probe sentence. |
| `minScore` | Vote Floor | `number` | config | `0.8` |  | match: similarity below which a hit does not vote (voice-index-match's 0.8). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Gives a live hour's window-local speakers one id per voice across the |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
