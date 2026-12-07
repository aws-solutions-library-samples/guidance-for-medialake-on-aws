# Content Routing Pipeline

Labels every ingested video with routing labels — **content type** (scripted, factual, news,
sports, music, …), **programme form** (long_form, short_form, news_form, music_form, …) and
**production stage** — and the model's confidence for each, written to the governed
`analysis.content-routing` namespace so they are searchable and usable by downstream routing.
Imported with the `content-routing-suite` package, which also brings `content-routing-schema` and
the two routing prompts (`content-routing-first-pass-prompt`, `content-routing-second-tier-prompt`)
— the rubric and wording live there, so they can be revised as prompt versions without a node
or pipeline release.

**When it runs:** when a video has both its **filmstrip** (`still/filmstrip`, from the default
video pipeline) and its **analysis WAV** (`analysis/audio`, made once per asset by the Analysis
Audio Pipeline, which the suite installs) — an `asset-conditions-trigger`, so the order the two
arrive in does not matter. Its first step resolves exactly that WAV, with no fallback. A new
version of either (a re-ingest makes a new filmstrip) starts a new run, which writes a new version
of `analysis.content-routing`.

**First pass (every video):** `content-routing-evidence` picks 16 frames across the whole asset
(2 %–97 %), the best within ±3 s of each target by black / flat / blur / duplicate gates, and
records every rejection in an evidence manifest. `content-routing-classify` sends them to Claude
Sonnet 5.5 (`anthropic.claude-sonnet-5-5`) through the Models Service with the first-pass prompt (answer enforced by its output
contract),
reasoning effort *low* — the setting that makes the confidence meaningful. If both the content
type and the programme form are at or above **0.95**, the result is recorded and the run ends.

**Second tier (the unsure ~40 %):** a 16 kHz copy is made from the analysis WAV
(`audio-normalize`; it reuses the one Transcription & Diarization registered from the same WAV
when there is one, and never decodes the original), three 30 s windows at 15/50/85 % of the duration are
transcribed by the internal Whisper large-v3-turbo model (`transcribe-speech-submit` →
`wait-for-async-job` → `transcribe-speech`), and `content-routing-classify` re-labels with the second-tier
prompt from the evidence node's 32 sheet frames on two 4×4 contact sheets plus the transcript
excerpts, reasoning effort *medium*. That
result is recorded with `routingTier: second_tier` and `routingStatus: routed_escalated`.

**Measured** with Amazon Nova 2 Lite as the classifier, on 132 dev assets (music, news, episodic, theatrical), weak labels: content type
98.4 %, programme form 94.5 %; first pass alone 96.1 % / 93.0 %. Cost ≈ $0.0034 per asset for the
first pass plus ≈ $0.016 for each escalated asset (most of it audio transcription). Not yet measured on Sonnet 5.5, which costs more per
token and may escalate a different share at the 0.95 threshold.

**Requirements:** Claude Sonnet 5.5 enabled in Bedrock for the deployment's region
(`anthropic.claude-sonnet-5-5`, reached through its cross-region inference profile); the internal Whisper model deployed (`audio_models`); the
Analysis Audio Pipeline installed (the Content Routing Suite carries it).
**Known limit:** a video with no audio track gets no analysis WAV, so it is not routed.

Tuning: `escalationThreshold` on the first-pass node (0.9 escalates ~8 %, 0.95 ~40 %);
`reasoningEffort` and the model on either classify node.

**Chaining on the labels.** Downstream pipelines start with a `metadata-trigger` on
`analysis.content-routing` and filter on the values, e.g. `editorialDomain in [news]`,
`productionStage eq finished_program`, `editorialDomainConfidence gte 0.9`. `rerun: once` runs them
once per asset; `rerun: on_change` re-runs them when a watched label changes and hands them the
previous and current values (`changed`) so they can clean up what the old label produced.
