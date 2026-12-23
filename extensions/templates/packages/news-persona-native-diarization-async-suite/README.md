# News Persona Native Diarization Async Suite

Imports the declarative news persona pipeline that diarizes a video entirely inside Media Lake — from the asset's analysis WAV, made once per asset by the Analysis Audio Pipeline this suite also installs — then partitions the whole transcript with a long-context model as a queued job and materialises the knowledge graph for every interview it finds: the interviews, their participants, topics, organizations and the people and places they mention, plus each interview's span on the `editorial.interviews` lane. It carries the partition prompt, the interview, topic and organization entity types, the five relationship types the graph writes and the interview lane schema. The pipeline starts when a video has both its analysis WAV and its viewing proxy; it is the native counterpart of the News Persona Diarization Async Suite.

## Prerequisites

- Anthropic Claude Sonnet 4.6 (`anthropic.claude-sonnet-4-6`) enabled in Bedrock for the deployment's region: the partition step calls it.
- The five self-hosted models native diarization calls: `pyannote-segmentation-3-0-onnx`, `whisper-large-v3-turbo-ct2`, `wav2vec2-align-en-onnx`, `sat-3l-sm-onnx` and `wespeaker-voxceleb-resnet34-lm-onnx`. Install them from **AI Models > Self-hosted > Media Lake models**. The package declares them (`model_requirements`), so the import plan says which are missing; importing does not install them.
- The default video pipeline, which registers the audio proxy the WAV is made from and the viewing proxy the pipeline waits for.

Install one news persona or interview package per tenant: this pipeline diarizes the asset itself and writes the same interview graph as the others, so two would write two interviews per video. Resources another installed package already holds are shared, not copied.

Each participant's stated `role` is written on its `has-participant` links (pipeline 1.1.0, Participants 2.0.0), so a person's page shows who they were in each interview.

Organizations and topics open on the Organization and Topic Entity Views. The package installs the relationship types those pages bind (including Key Entities, which only the live source package writes); a section with no links hides itself.
