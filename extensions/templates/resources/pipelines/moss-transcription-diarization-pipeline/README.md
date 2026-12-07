# MOSS Transcription & Diarization

Transcribes and diarizes ingested audio or video with the self-hosted
**MOSS-Transcribe-Diarize 0.9B** model (`internal/moss-transcribe-diarize-0-9b`), served on a
SageMaker async GPU endpoint behind the Models Service. Speaker labels are anonymous and
asset-scoped; MOSS emits segment timestamps, not word timestamps.

Graph: ASR derivative (16 kHz mono) → `plan-time-windows` (fixed, `window_seconds`,
`overlap_seconds`) → `map-items` over `transcribe-window-submit` → `stitch-diarized-windows`
(seam de-duplication + overlap speaker linking) → `link-speakers-by-voiceprint` (voiceprint
fallback, only when a speaker is left unlinked) → `build-diarization-output` → managed
`text/caption` + `text/transcript`, the `audio.speaker-turns` lane and `speech.diarization`.

An asset no longer than `window_seconds` (default 5400 s) is one MOSS call. Longer assets are
split into overlapping windows; every window decodes the original audio, so timestamps stay in
asset time. `overlap_seconds` is shared by the planner and the stitch node so the seam cut and
the linking window agree.

The `moss-transcribe-diarize-0-9b` model must be installed as a runtime model
(`POST /models/runtime/install`) and ready. See `moss-transcription-diarization-eval-pipeline` for the
variant that changes nothing an asset's users see.
