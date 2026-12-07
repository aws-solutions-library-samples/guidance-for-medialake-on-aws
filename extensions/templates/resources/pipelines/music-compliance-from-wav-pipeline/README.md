# Music Compliance From WAV Pipeline

Detects where an asset's audio contains music and identifies the recordings, reading the analysis WAV the asset already has (`analysis/audio`) instead of making one. It writes the same two lanes as the Music Compliance Pipeline: Music Detection (`audio.music-detection`) and Music Identification (`audio.music-identification`). Triggered manually (from the asset, the pipelines view, or POST /pipelines/{id}/executions with {"input": {"detail": {"asset_id": "..."}}}).

The Music Compliance Pipeline runs this same graph; install that one instead. The Analysis Audio Pipeline makes the WAV once per asset, by itself when the asset's audio proxy is registered or by hand for older assets. Resolve Analysis Audio asks for `analysis/audio` with no fallback, so an asset that has no analysis WAV fails at that first step, before anything is sent or billed.

By default both analyses run on AudioShake (`audioshake/music_detection` and `audioshake/music_identification`). Prerequisite: onboard AudioShake as an inference provider with its API key; without it the submit steps cannot resolve their models, which is why this template is not auto-hydrated. AudioShake bills credits per minute of audio for each analysis, and refuses inputs over 2,000,000,000 bytes (about 2 h 53 min of the WAV); a larger file is refused before any credit is spent.

`min_identification_confidence` drops identification matches scored below it (0 to 1): a dropped match stays in the lane as unidentified music with both scores and a `matchDropped` flag. The default, 0, keeps every match.

The two lanes are not seeded on a deployment and a standalone import does not bring them. Install the Music Compliance Suite package, which carries both segment schemas, or import `music-detection-segment-schema` and `music-identification-segment-schema` first.
