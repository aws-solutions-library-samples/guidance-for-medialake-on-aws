# News Interview Lower-Third Live Pipeline

The [News Interview Lower-Third Pipeline](../news-interview-lower-third-pipeline/README.md) run once per completed live hour. A live source cut into hours (derived assets) gets a transcript slice per window from `live-source-transcript-pipeline` and frames per window from [`live-source-filmstrip-pipeline`](../live-source-filmstrip-pipeline/README.md); this pipeline turns a finished hour into the interview lane, the person, organization, topic and location entities and the interview graph edges, on the hour asset.

**When it runs.** `hour_complete` starts on `AssetMediaTimelineChanged` with `state: complete` and `derived: true`, once per hour (a duplicate delivery names the same execution, so it starts nothing twice).

**Before the analysis.**

1. `transcript_ready` (Await Lane Coverage) checks every 20 s until the hour's `audio.transcript` lane covers the hour's end, at most `live_hour_max_wait_seconds` (default 600, at most 840). At the limit the run goes on with the lane as it is. A window with no speech still counts as covered, so the limit is the backstop for a window that is never transcribed.
2. `seal_filmstrip` (Append Window Filmstrip, `mode: seal`) registers the hour's filmstrip from every stored frame, so the frame step reads the complete set. A seal that fails on S3 or the Asset Service ends `skipped: seal_failed` and the run goes on with the last registered version.
3. `export` (Export Segment Transcript) writes the lane as the rich JSON transcript, with each speaker label scoped to the window that produced it (`w03_spk_0`).
4. `has_speech` goes on only when the transcript has at least `min_sentences` (default 10) sentences; otherwise `no_speech` ends the run without error and nothing is written.

**The analysis** is the VoD consumer's, step for step, from `load_output` on, with five differences: `extract_frames` (Extract Lower-Third Frames 1.4.0, `frameSource: filmstrip`) chooses the name-card crops the filmstrip captured instead of decoding media, by `live_lower_third_frame_selection` (`nearest_turn` by default: the frames nearest 3, 7 and 12 s into each speaker turn), capped at `live_lower_third_max_frames` (default 300, sampled evenly over the hour); the frame fan-out runs 20 reads at a time over at most 400 frames; the partition's wait is 5400 s, so the whole run ends within `settings.timeout` (7200 s); name cards are read with `lower-third-extraction-live-prompt`, the shared prompt's text with prompt caching off (keep the two in step); and `partition_guard` checks the partition before `normalize_partition`.

**A placeholder partition fails the run (1.1.0).** `partition_guard` (Guard Partition Output) rejects an answer with no usable segments, a time that does not parse, an end not after its start, or less than half the transcript covered, and re-runs the same partition request up to `live_partition_max_retries` times (default 2, at most 3). With `live_partition_retry_enabled` off, or once the retries are used up, the step fails and the run ends `FAILED` instead of writing no interviews.

**Retries plan harder, and cues are numbered (1.2.0).** `partition_guard` sends its retries at `live_partition_retry_reasoning_effort` (default `high`; `same` retries at `low`, as 1.1.0 did). A placeholder is the model choosing not to plan at effort `low`, and an identical retry has the same odds; at `high` it plans. The first call stays at `low`, so the cost of a retry (about $0.17 and 2 minutes) is paid only when the first answer is rejected. `load_output` numbers the transcript cues (`cueIds`), so the evidence ids the prompt asks for name a cue.

**Off the retired entity nodes (1.2.1).** The body pins collect-entities 1.2.1 and materialize-entity-graph 1.3.2, which read and write entity links through `/entities/assets/...` and `POST /entities/batch`; 1.2.0 pinned versions that call the removed `/entities/asset/...` routes. Nothing else changes.

**Speaker ids are per window.** Each window is a separate Amazon Transcribe job, so one person speaking across windows gets several ids. The partition names each from the dialogue, and ids named alike converge on one person entity. A name card names only the id it was read under, so a long interview has fewer participants named from their own card than the same interview in a file.

**Throughput.** Every source closes its hour at the same instant, and the concurrency limit (`live_hour_max_concurrent_executions`, default 12) counts runs waiting for their transcript too. The pipeline supports about `maxConcurrentExecutions × 3600 / (wait seconds + analysis seconds)` sources: about 28 at 12 slots, 600 s of wait and 900 s of analysis.

Installed by the `live-source-interviews` package, which also needs `live-source-analysis` for the transcript lane.

Since 1.1.0 the pipeline writes each participant's stated `role` (free text, such as a job title) onto its `has-participant` links, next to `speakerId` and `nameSource`. A participant the extraction gave no role writes nothing. It needs Participants 2.0.0 (`role` replaced the `participantRole` enum), which the packages that install the pipeline floor.
