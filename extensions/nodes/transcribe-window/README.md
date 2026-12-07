# Transcribe Windows

Transcribes a long asset window by window — one async Models job per window, all submitted before any is awaited, so they decode concurrently and the pipeline pays the SLOWEST window rather than the sum. Use it in place of Submit Speech Transcription -> Wait For Async Job -> Collect Speech Transcription when an asset is too long for a single pass: one Models job is one model invocation on a Lambda pinned at 900 s, and at this deployment's measured real-time factor of ~1.121 that decodes about 800 s of speech, so an asset of 13 minutes or more cannot be transcribed in one pass at all. Reads its windows from Plan Time Windows' 'items' — which is also the key inside a Map Items chunk, so it serves a direct edge and a Map processor slot unchanged. The ASR crops per region and returns cues in ASSET time, so windows merge by concatenation with no offset arithmetic; there is no per-window offset to get wrong.

## Inputs

- `windows` — any. Plan Time Windows' output, whose 'items' are the windows to decode. The audio is NOT read from here — a window carries a timeline, not a file — so audioS3Uri must be configured.

## Outputs

- `transcript` — any. segments (all windows' cues concatenated, in asset time), segment_count, window_count, per-window job ids and wait times, waited_seconds (the slowest window, not the sum), plus the detected language and the LOWEST language confidence across the windows.

Runs as `lambda`.
