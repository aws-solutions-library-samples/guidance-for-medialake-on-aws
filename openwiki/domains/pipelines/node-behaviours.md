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
greedy join loses most words when a token such as `U.S.` splits into `U` and `S`. The JSON and the WebVTT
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

## Related

- [Deployment](deployment.md)
- [Async jobs](async-jobs.md)
- [Run groups](run-groups.md)
- [Nodes](../nodes/overview.md)
- [Node middleware](../../concepts/node-middleware.md)
