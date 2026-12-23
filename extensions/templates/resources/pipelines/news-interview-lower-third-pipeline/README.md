# News Interview Lower-Third Pipeline

Consumer of the native speech diarization producer: once an asset has both its viewing proxy and the speech.diarization namespace, reads the pinned diarization transcript, reads the on-screen name cards (lower thirds) from the pinned proxy per speaker turn, partitions the transcript into interviews with an asynchronous long-context model, and materialises the interview knowledge graph with participants named and corrected from the broadcaster's captions — plus mentioned people, topics, organisations, spoken locations and the editorial.interviews lane. Diarizes nothing itself.

## Model

The import variable `lower_third_model_id` (default
`anthropic.claude-sonnet-5-5`) sets the model of all four model calls: the transcript
partition (`n_analyze_text`, `n_analyze_collect`) and the two lower-third readers
(`n_analyze_frame`, `n_read_lower_thirds`). Use the provider model id as the Models Service
catalog holds it, without a cross-region prefix; the model must accept image input.

Claude Sonnet 5.5 thinks by default, and its thinking shares the output budget with the
answer. The partition therefore runs on analyze-text with `reasoningEffort: low`,
`maxTokens: 40000` and no `temperature` (a reasoning model refuses one). With 32000 tokens,
temperature 0 and no effort, the partition stopped before its JSON was complete: `Model did not produce a schema-conformant object (finishReason: length)`. The
readers allow 2048 tokens. If you switch to a model that rejects a reasoning setting, set
`reasoningEffort` to `none` on both partition nodes as well.

`backend/tests/templates/test_shipped_llm_settings_suit_their_model.py` refuses a shipped
pipeline whose settings its model rejects; add a model that thinks by default to its
`THINKS_BY_DEFAULT` table before shipping it here.

## An asset with no lower-third frames

When `extract_frames` finds no frames to read, the asset still gets its interviews, with
participants named from the transcript only. `read_lower_thirds` takes
`mapManifestUri: {{nodes.map_read.output.manifest_uri ?? null}}`: an empty `map_read`
fan-out reports no `manifest_uri`, and read-lower-thirds reads null as "no fan-out" and
returns no frames. Without the `?? null` default the unresolved value would fail
`read_lower_thirds` and the run would write nothing.

## Content-routed version

[News Interview Lower-Third Pipeline (Content Routed)](../news-interview-lower-third-routed-pipeline/README.md)
runs this chain, with web-verified entities, only once Content Routing has also classified
the asset. News Persona Package installs that one, bound to the Content Routing schema at
import. If a tenant has both, disable one, or every routed asset runs twice.

Since 1.1.0 the pipeline writes each participant's stated `role` (free text, such as a job title) onto its `has-participant` links, next to `speakerId` and `nameSource`. A participant the extraction gave no role writes nothing. It needs Participants 2.0.0 (`role` replaced the `participantRole` enum), which the packages that install the pipeline floor.
