# Speaker Turns From WAV Pipeline

Diarizes an asset's audio — who speaks when — reading the analysis WAV the asset already has (`analysis/audio`) instead of making one, and writes one span per speaker turn to the Speaker Turns lane (`audio.speaker-turns`), the same system lane the Speaker Turns Pipeline and the native diarization pipelines write. Triggered manually (from the asset, the pipelines view, or POST /pipelines/{id}/executions with {"input": {"detail": {"asset_id": "..."}}}). The write is skipped, not failed, when the audio has no speech.

The Speaker Turns Pipeline runs this same graph; install that one instead. The Analysis Audio Pipeline makes the WAV once per asset, by itself when the asset's audio proxy is registered or by hand for older assets. Resolve Analysis Audio asks for `analysis/audio` with no fallback, so an asset that has no analysis WAV fails at that first step, before anything is sent or billed.

By default the diarization runs on AudioShake: `diarization_model` is `audioshake/diarization`. Prerequisite: onboard AudioShake as an inference provider with its API key; without it the submit step cannot resolve its model, which is why this template is not auto-hydrated. AudioShake bills credits per minute of audio, and refuses inputs over 2,000,000,000 bytes (about 2 h 53 min of the WAV); a larger file is refused before any credit is spent.

The Speaker Turns lane is seeded on every deployment, so this pipeline imports no schema.
