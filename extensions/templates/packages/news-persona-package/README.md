# News Persona Package

Installs Transcription & Diarization, Content Routing, and the content-routed lower-third interview consumer with its complete knowledge graph. The producer registers durable managed WebVTT captions and a rich JSON transcript before its final completion summary. Once the asset also has a viewing proxy, the consumer resolves the registered transcript, reads on-screen name cards per speaker turn, partitions interviews, and populates participants, mentioned people, topics, organisations, spoken locations, and the Interview Entity Page. This package is mutually exclusive with the Native Speech Diarization Suite and News Interview Extraction Suite — install one. It also installs the Analysis Audio Pipeline: Transcription & Diarization starts when the asset's analysis WAV is registered — which that pipeline does once per asset after the default pipeline registers the audio proxy — or by hand, and makes its speech copy from the WAV.

## Prerequisites

The producer calls five self-hosted models: `pyannote-segmentation-3-0-onnx`, `whisper-large-v3-turbo-ct2`, `wav2vec2-align-en-onnx`, `sat-3l-sm-onnx` and `wespeaker-voxceleb-resnet34-lm-onnx`. Install them from **AI Models > Self-hosted > Media Lake models** before the first run. The package declares them (`model_requirements`), so the import plan says which are missing; importing does not install them. The lower-third consumer uses the model set by the import variable `lower_third_model_id`, default `anthropic.claude-sonnet-5-5`, which must be available in the deployment region and accept image input. Why the partition allows 40000 output tokens and sends no temperature on that model is in the [News Interview Lower-Third Pipeline README](../../resources/pipelines/news-interview-lower-third-pipeline/README.md#model); its reasoning effort is the consumer's `lower_third_partition_reasoning_effort` variable (default `medium`).

## Merge reviews

When the Entity Service cannot tell two same-name people apart, Resolve Entities opens an `identity_merge` review for the pair with no configuration, and it waits unassigned in the **Identity** queue until a member of the queue claims it. Until an admin adds members to the Identity queue (Review settings), only admins see these reviews. `person_merge_review_queue_id` sends them to another queue.

## Web-verified entities

The package installs [News Interview Lower-Third Pipeline (Content Routed)](../../resources/pipelines/news-interview-lower-third-routed-pipeline/README.md), which checks every person and organisation with Amazon Bedrock AgentCore Web Search before the entity is created: a misheard name is corrected from cited sources, a company taken for a person becomes an organisation, and up to three sources are kept on the entity. Entities are created once per identity through Resolve Entities, and a person is reused across assets only when their affiliation agrees. The package also carries the Programme segments schema (`editorial.segments`, the parts of a programme that are not interviews) and the Entity Web Classification prompt.

Before installing, deploy the nodes and the pipelines stack (it carries the Web Search permission). The classifier defaults to Claude Haiku 5.5 (`lower_third_classifier_model_id`); it must be available in the deployment Region. Where AgentCore Web Search is not available, the consumer still runs and keeps names as extracted.

## Content-routed consumer

The package installs one lower-third consumer, [News Interview Lower-Third Pipeline (Content Routed)](../../resources/pipelines/news-interview-lower-third-routed-pipeline/README.md), and the Content Routing it needs. The consumer starts once the Content Routing Pipeline has classified the asset and its `editorialDomain` is in the import variable `lower_third_routed_editorial_domains` (default `[news]`). Widen it, for example to `[news, factual]`, to run lower thirds on more content. An asset whose routing later changes to a listed domain starts then.

The package carries the Content Routing schema, both routing prompts and the Content Routing Pipeline under the logical ids Content Routing Suite uses, so routing always runs and the consumer waits for the namespace the routing pipeline writes (`analysis.content-routing`, named literally by both). The import asks for nothing:

- **Content Routing Suite already installed:** the import adopts its schema, prompts and pipeline. The tenant keeps one copy of each.
- **Content Routing Suite installed later:** it adopts this package's copies.
- Uninstalling either package keeps a shared resource while the other still uses it.

The Content Routing Pipeline's model (see its [README](../../resources/pipelines/content-routing-pipeline/README.md)) must be available in the deployment region.

The unrouted News Interview Lower-Third Pipeline is not part of this package. If a tenant also installs it, disable one of the two consumers, or both run on every routed asset.

## Assets with no lower-third frames

An asset with speech but no extracted lower-third frames gets its interviews, named from the transcript only.

Each participant's and on-screen speaker's stated `role` is written on its `has-participant` links (pipeline 1.1.0, Participants 2.0.0), so a person's page shows who they were in each interview.

Organizations and topics open on the Organization and Topic Entity Views. The package installs the relationship types those pages bind (including Key Entities, which only the live source package writes); a section with no links hides itself.
