# Live Source Transcript

Transcribes a live source window by window, as the assets service announces each window (`MediaWindowReady`), and publishes every window's cues as that window's slice of the `audio.transcript` lane on the asset the window belongs to: the derived asset whose range covers it when the source's connector cuts derived assets, else the source asset itself.

Five steps. `fetch` (Stage Media Range, audio stem only) reads the window's stored media through the owning connector's generic read route and places it on the asset's timeline, so the pipeline knows no store. `submit` starts an Amazon Transcribe batch job on the stem through the Models Service; `wait` parks the execution on a task token until the provider's completion event; `transcribe` reads the finished job once, keeping only the words that start inside the window (the stem runs a few seconds into its neighbours, and each word belongs to exactly one window); `transcript_segments` writes the cues as a slice write, replacing only the window's own span of the lane.

Set `transcribe_language` at import (default `en-US`): Amazon Transcribe has no reliable language identification for a one-minute window.

Installs alone, or as part of the `live-source-analysis` package beside the vectors pipeline. Runs for every live source of every connector that reports a media timeline; it names no connector, store or integration.
