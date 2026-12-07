# Speaker Turns Pipeline

Diarizes an asset's audio — who speaks when — and writes one span per speaker turn to the asset's Speaker Turns lane (`audio.speaker-turns`), the same system lane the native diarization pipelines write. Triggered manually (from the asset, the pipelines view, or POST /pipelines/{id}/executions with {"input": {"detail": {"asset_id": "..."}}}). The diarization is submitted through the Models Service and awaited as an async job; the collected turns are written in one batch, and the write is skipped, not failed, when the audio has no speech. Works on any asset that carries audio, including the audio track of a video container.

By default the diarization runs on AudioShake: `diarization_model` is `audioshake/diarization`. Prerequisite: onboard AudioShake as an inference provider with its API key; without it the submit step cannot resolve its model, which is why this template is not auto-hydrated. AudioShake bills credits per minute of audio.

Why the analysis WAV: AudioShake refuses inputs over 2,000,000,000 bytes, and the pipeline sends the asset's `analysis/audio` WAV (48 kHz, 16-bit, stereo PCM), which fits up to about 2 h 53 min of audio and is lossless from its source. It reads the WAV the asset already has and makes none: the Analysis Audio Pipeline makes it once per asset, by itself when the asset's audio proxy is registered or by hand for assets ingested earlier. Resolve Analysis Audio asks for `analysis/audio` with no fallback, so an asset without a WAV fails at that first step, before anything is sent or billed. A WAV over the limit is refused before any credit is spent.

The Speaker Turns lane is seeded on every deployment, so this pipeline imports no schema.
