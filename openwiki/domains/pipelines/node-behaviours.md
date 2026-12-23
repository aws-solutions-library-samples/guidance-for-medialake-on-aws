---
type: Domain Topic
title: Node behaviours that shape pipelines
description: The node runtimes the service provisions, and how the streaming transcode, wait-for-ingest,
  partial media info, social reframing and diarization nodes behave inside a pipeline.
status: draft
owners:
- media-platform
sources:
- id: runtime-facts
  title: backend/src/pipelines/domain/runtime_facts.py
  resource: ../../../backend/src/pipelines/domain/runtime_facts.py
- id: node-runtimes
  title: layers/build_config/node_runtimes.py
  resource: ../../../layers/build_config/node_runtimes.py
- id: streaming-transcode-manifest
  title: extensions/nodes/streaming-transcode/1.0.0/node-manifest.json
  resource: ../../../extensions/nodes/streaming-transcode/1.0.0/node-manifest.json
- id: wait-for-ingest-manifest
  title: extensions/nodes/wait-for-ingest
  resource: ../../../extensions/nodes/wait-for-ingest
- id: source-media-info
  title: extensions/nodes/source-media-info
  resource: ../../../extensions/nodes/source-media-info
- id: mediaconvert-submit-manifest
  title: extensions/nodes/mediaconvert-submit
  resource: ../../../extensions/nodes/mediaconvert-submit
- id: register-renditions
  title: extensions/nodes/register-renditions
  resource: ../../../extensions/nodes/register-renditions
- id: request-download
  title: extensions/nodes/request-download
  resource: ../../../extensions/nodes/request-download
- id: align-words-handler
  title: extensions/nodes/align-words/1.0.0/src/handler.py
  resource: ../../../extensions/nodes/align-words/1.0.0/src/handler.py
- id: build-diarization-transcript
  title: extensions/nodes/build-diarization-output/1.0.0/src/transcript.py
  resource: ../../../extensions/nodes/build-diarization-output/1.0.0/src/transcript.py
- id: diarization-contract
  title: contracts/diarization-transcript
  resource: ../../../contracts/diarization-transcript
- id: native-diarization-body
  title: extensions/templates/resources/pipelines/native-diarization-pipeline/1.0.0/body.json
  resource: ../../../extensions/templates/resources/pipelines/native-diarization-pipeline/1.0.0/body.json
- id: native-diarization-body-routes
  title: extensions/templates/resources/pipelines/native-diarization-pipeline/1.0.1/body.json
  resource: ../../../extensions/templates/resources/pipelines/native-diarization-pipeline/1.0.1/body.json
- id: async-job-infra
  title: infra/constructs/domain/async_job_infra.py
  resource: ../../../infra/constructs/domain/async_job_infra.py
---

# Node behaviours that shape pipelines

## Overview

The nodes domain owns node manifests and versions. This page describes the behaviour of a few nodes that
the Pipelines service must provision or wire in a particular way, and the shipped templates that use them.

## Rules and behaviour

**Runtimes.** The provisioner creates a node function in the runtime that the node's manifest names. It
takes the default handler and the CPU architecture (`arm64` by default) from `domain/runtime_facts.py`, a
copy of the registry in `layers/build_config/node_runtimes.py` that is safe to import in the Lambda. A parity
test keeps the two equal. The runtimes with a registry entry are `python3.13`, `nodejs24.x`, `java21` and
the OS-only `provided.al2023` and `provided.al2` for Rust and Go. A pinned older version of a family, such
as `python3.12`, resolves by family prefix. All four middlewares (Python, JavaScript, Java and Rust) check
`FailedEntryCount` of `PutEvents`, so a rejected node event is not silent. The shared behaviour is in
[node middleware](../../concepts/node-middleware.md).

**Streaming transcode.** `streaming-transcode` runs on `ecs_fargate` with 8 vCPU, 16 GiB of memory and 200
GiB of disk, and its timeout is 28,800 seconds. The Streaming Video Pipeline starts it on
`ObjectIngestStarted` with `decodable_from_start: only`. While the upload is still in progress:

- the node lists the upload's parts every 2 seconds, fetches new ones and appends them to a spool file
  strictly in part order, even when parts arrive out of order;
- a loopback HTTP server serves that prefix and blocks a read past it;
- one ffmpeg process reads the spool as a non-seekable input, because a seekable MP4 input is read at the
  end of `mdat` before anything is decoded. It writes MP4 clips of `clip_seconds` (default 30, rounded to a
  whole number of `segment_seconds`, default 6, with a keyframe forced on that grid) and a fragmented MP4;
- each closed clip is uploaded under the step's artifacts and announced as a `FanOutItem` event from source
  `media-lake.fanout` on the topic `clip_topic` (default `streaming-clips`). The item carries the asset, the
  upload, the clip index, the start and end in seconds and milliseconds, the segment length, the URI and the
  attempt. A refused entry is retried and then logged with the record marked `announced: false`;
- at completion the node compares the object's multipart ETag with the composite of the parts it fed, and
  the sizes. A mismatch re-encodes from the completed object as attempt 2;
- the fragmented MP4 is remuxed to a `faststart` MP4 and published to the Derived bucket as a registerable
  `proxy` component.

The pipeline role and its boundary allow `s3:ListMultipartUploadParts`. The Streaming Video Pipeline
registers the output as `proxy/viewing` and then runs the post-upload graph of the Default Video Pipeline,
which excludes decodable uploads. The Streaming Clip Embeddings pipeline consumes the topic. It generates
embeddings for each clip by `mediaUri` with fixed segments and stores them with `timeOffsetMs` set to the
clip's `start_ms`, with `replaceAssetVectors` off.

**Partial media info.** `source-media-info` declares `consumes.constraints.allowReceiving`. The declaration
must be in the manifest, because the middleware resolves the subject before the handler runs and would
refuse a `receiving` asset otherwise. For a `receiving` location the node reads the first part of the upload
with S3 `GetPart`, a `GetObject` whose build step rewrites the query to `part=&uploadId=...&partNumber=1`
so that the SDK signs it. Its output carries `partial_object: true` and is not written back. The pipeline
role (`_build_s3_data_statements`) and its boundary allow `s3:GetIncompleteUpload`. The Default Video
Pipeline wires the trigger to Media Info for the first part, then Wait for Ingest, then the rest of the graph
starting with a full Media Info. See [async jobs](async-jobs.md) for Wait for Ingest.

**Compound-trigger pipelines.** The shipped Analysis Audio Pipeline and Transcription & Diarization have a
manual trigger first and a `representation-registered-trigger` second, on `proxy/audio` and on
`analysis/audio`. The deploy worker provisions one rule per trigger into the pipeline's one queue and one
trigger worker. The deploy-time self-loop check accepts both, because neither trigger listens to a purpose
its body registers. The first trigger being manual puts the pipeline in the run pickers.

**Transcription and diarization.** The standalone resource id is `native-diarization-pipeline`. It starts on
`RepresentationRegistered` with `analysis/audio`, or by hand. Its presign step resolves `analysis/audio`
with no fallback, and the audio-normalize step with `emit_asr_derivative: true` makes the `analysis/speech`
copy from that WAV. The automatic start therefore runs once per asset, after its first WAV.

A successful run stages a rich JSON transcript and a speaker-attributed WebVTT file, copies both to
content-addressed managed Derived locations, and registers deterministic `text/transcript` and
`text/caption` representations with exact `analysis/speech` lineage. Registration must clear the managed
pending-lifecycle tag and publish each representation version's bounded `transcription` embedded summary
before the final `speech.diarization` write. That asset namespace keeps only the status, the language,
the speaker and sentence counts, the caption and transcript representation ids and versions, and the version
of the speaker-turn lane.

Words are joined to the ASR probabilities by a document-wide monotonic alignment. The alignment step
refuses coverage below 0.9 (`minimumAsrProbabilityCoverage`, default `MIN_ASR_JOIN_COVERAGE`), because a
greedy join loses most words when a token such as `U.S.` splits into `U` and `S`. Coverage is the
aligned words that picked up a Whisper probability divided by the aligned words that have a join key and
that Whisper scored. A miss with fewer than `tooLittleSpeechWords` (default 100) joinable words is too
little speech to align, not a fault: ten tokenisation disagreements already put any document under 100
words below 0.9, and 100 words is about 40 seconds of speech at 150 words a minute.

**Files with no speech.** A file with no speech ends the run as a success with an empty result. Three
steps report it with `no_speech: true` and a `note`: the alignment plan when the transcript is empty, the
alignment collect step when there is too little speech to align, and the voiceprint step when no sentence
was embedded. In the 1.0.1 body a `conditional-branch` after each of them routes `no_speech` to a
`transform` step that ends the run with the note, so no speaker turns, captions or `speech.diarization`
summary are written. A transcript path that holds no string, or a failed model job, still fails the run.
Because the body branches, it runs one step after another: the speech copy is registered before voice
activity detection, and the voice index runs before the outputs are built, so `speech.diarization` stays
the last write. The compiler emits a body with a `conditional-branch` on its sequential Choice path
instead of parallel waves (`has_branching` in `SfnDefinitionGenerator.generate`), so ten steps that 1.0.0
ran in four waves now run one after another: `register_asr` and `plan_vad`; `build_output` and
`voice_index_prep`; `speaker_turns`, `register_caption`, `register_transcript` and `voice_index`;
`diarization_meta` and `voice_match`. The JSON and the WebVTT
are sentence level. The `audio.speaker-turns` lane merges adjacent sentences of the same non-empty speaker
across gaps of at most one second. A merged row keeps the source sentence ids and count, aggregates only
measured ASR word probabilities and omits confidence when none was measured.

Consumer pipelines add `text/transcript` to their compound readiness conditions and pass the
trigger-pinned representation id and version to `presign-url`. The Assets resolver returns that current or
historical generation, so a producer rerun cannot move a consumer to newer transcript bytes after its
trigger fired.

**Diarization transcript contract.** `contracts/diarization-transcript/` holds the schema, a README and two
fixtures. The producer (`build-diarization-output`), the `diarization-json` readers of `load-output` and the
parity scorer share it, and a contract test checks them (consumer `diarization-transcript` in
`contracts/consumers.json`). Readers follow these rules.

- `speaker_id: ""` means unattributed.
- `language_confidence: null` means not detected, which differs from `0`.
- A sentence's `confidence` and a word's `probability` use `null` for an unmeasured ASR value.
- `confidence_coverage` records how much of the aligned document was measured.
- `word_id_range` is not portable between producers.
- `words` is optional.

**Social reframing.** Three nodes and three templates reframe video.

- `mediaconvert-submit` renders `reframed_video` outputs at a catalog of social ratios. The `framing`
  parameter is `center_crop` (the default, fills the frame and cuts the overflow evenly), `letterbox`,
  `smart_crop` (Elemental Inference follows the region of interest, for vertical and square outputs) or an
  object `{kind: anchored_crop, anchor}` or `{kind: crop_plan, boxes}`. A `crop_plan` with several boxes
  renders in one job and must be the run's only output. The completion leg reports the reframed outputs
  and does not register them.
- `register-renditions` copies the outputs to the Derived bucket and registers them as `proxy/reframe`
  representations or as `DERIVED_FROM` assets.
- `request-download` asks the downloads service for a download on the initiator's behalf.
- The templates are `social-reframe-pipeline` (the Bin), `social-reframe-collection-pipeline` (one
  collection) and `batch-download-pipeline` (a zip on settlement, started by `batch-settled-trigger`).

Node functions receive `MEDIACONVERT_QUEUE_ARN`, a queue with an Elemental Inference feed budget, from
`infra/constructs/domain/mediaconvert_infra.py`. The platform-hydrated `batch-download-pipeline` therefore
affects only users who start a reframing pipeline. See [run groups](run-groups.md).

### Asset service nodes

Eleven nodes work on assets, search, entities and notifications through the platform services. They
act as the `pipeline-node` service identity across the whole tenant, not as the person who started the
run (`request-download` is the exception). Whoever can edit a pipeline can therefore make it read
every asset in the tenant, change asset state, remove representation files for good, comment as the
pipeline and notify any member. The shared code is in
[node middleware](../../concepts/node-middleware.md#asset-targets-tenant-limits-and-run-context).

| Node | What it does |
|---|---|
| `search-assets` | Runs `POST /search` with a profile, filters, an optional semantic part and `purposes`. Assets only unless `include_moments` is on. Pages by cursor up to `limit`. It never spills results to storage: a result too big to pass inline fails the step and says to lower `limit`. |
| `find-assets` | Finds assets by checksum, by storage location or by identifier (`mode`). Returns `found` and `missing`; `fail_when_missing` fails the step. |
| `get-asset` | Reads assets and, by `include`, metadata, representations, relationships, lifecycle and storage. At most 100 assets a step. |
| `set-asset-state` | `archive`, `unarchive`, `trash`, `restore` (scope `asset`) or `remove` (scope `representations`). Reports `changed`, `unchanged` and `refused`. |
| `add-asset-comment` | Posts a comment on each picked asset, authored "Pipeline: <pipeline name>". A comment for a picked representation lands on its asset. |
| `send-notification` | Sends one `pipeline_message` to listed users, teams and optionally the person who started the run. |
| `get-entity` | Reads entities by id, with `metadata`, `relationships` and `key_art`. A `no_access` answer counts as missing. |
| `vector-search` | Queries a vector route (`routeAlias`) with a wired vector. `asset_ids` limits the answer; `min_score` and `exclude_self` are applied in the node. |
| `set-storage-tier`, `request-download`, `retrieve-offline-media` | Move files between tiers, request a download, bring offline files back. They take the same target settings. |

**Picking assets and representations.** Every node that acts on assets takes the same four settings.

| Setting | Meaning |
|---|---|
| `items` | Asset ids or `{asset_id, representation_id?, purposes?}` rows, usually wired. Not given: the upstream payload (a non-empty `params.batch.produced`, then the upstream `items` list, then a non-empty `representations`, then the run's subject asset). A `produced` that is present decides alone: a non-empty list is the answer, anything else (empty, `None`, an object, text) is nothing to act on, as is a `params.batch` that is not an object. An upstream `items` that is present (a list, a dict, JSON text, even empty; one that cannot be read gives no targets), stops with nothing to act on and never reaches the subject asset. Given but empty: nothing to act on. No node then falls back to the run's own asset. |
| `scope` | `asset` (every file of the asset, proxies included) or `representations`. The default is `asset`; the three tier and download nodes default to `representations` with `source/original`. |
| `purposes` | With `representations`: keep representations with one of these purposes. Set by the author, it beats what an item carries. |
| `representation_ids` | With `representations`: exact ids. They win over everything else; ids the asset does not hold fail the step. |

With scope `representations`, for each item the first that applies: the node's `representation_ids`; the node's `purposes`; the item's `representation_id`; the item's `purposes`; the node's built-in default (`source/original` for the tier, download and retrieval nodes). A setting the author typed beats what an item carries; an item beats a default. A rule that lands on exactly the item's own file keeps the item's `version_id`. `scope: representations` with nothing picked fails the step; it is never read as all. A list filter on a read node (`search-assets` `purposes`, `vector-search` `asset_ids`, `get-entity` `entity_ids`, `find-assets` `checksums` and `identifiers`) that is given but empty matches nothing; not set, it is no filter. A `search-assets` step that names a profile the search did not use fails. A node that
returns assets writes them as `items` in the same form, so the next node reads them without a
transform step. When no target is left, `set-asset-state`, `get-asset`, `add-asset-comment`,
`set-storage-tier` and `retrieve-offline-media` fail the step unless `fail_when_empty` is off
(default on); with it off the step succeeds and changes nothing.

**Limits.** Two tenant settings bound the write nodes and can be changed at once with
`PATCH /tenants/{tenantId}/settings` (API only, no screen): `pipelineMaxItemsPerStateChange`
(1 to 500, default 100) for `set-asset-state` and `add-asset-comment`, and
`pipelineMaxNotificationRecipients` (1 to 200, default 50) for `send-notification`. A node's own
`max_items` or `max_recipients` can only lower the tenant value. Over the cap the step fails and
nothing changes. Read limits (the search page size, 100 assets for `get-asset`, `top_k`) are fixed.

**State changes and retries.** `set-asset-state` reads the asset revision, sends the command and
re-reads on `REVISION_CONFLICT`, three tries at most; an asset already in the wanted state is
`unchanged`. `dry_run` reads only. `remove` calls the remove-representation route and refuses
`source/original`; the service also refuses a connector's own storage, a held asset and an
asset that is trashed, purging or archived (see [lifecycle](../assets/lifecycle.md#removing-a-representation)).
Comment, notification and tier-move keys are hashes of the execution, the step and the Map
iteration (and the target), so a retry repeats the same call and each iteration acts once.
Boolean settings are read strictly: the text `"false"` is false, and a value that cannot be read
fails the step.

**Run context.** `pipeline_name` and `triggered_by` are on every node's context. `triggered_by` is
empty when no person started the run.

**Redeploy.** `set-storage-tier`, `request-download` and `retrieve-offline-media` changed their
settings in place at 1.0.0: the old `items` shapes, `include_derived` and `representation_id` are
gone. A pipeline that holds one of them must be updated and redeployed. The shipped
`batch-download-pipeline` already uses the new settings.

## Related

- [Deployment](deployment.md)
- [Async jobs](async-jobs.md)
- [Run groups](run-groups.md)
- [Nodes](../nodes/overview.md)
- [Node middleware](../../concepts/node-middleware.md)
