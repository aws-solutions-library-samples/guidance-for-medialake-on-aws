# Live Source Vectors

Makes a live video source searchable while it is still live. One run per window the assets service announces (`MediaWindowReady` with `media_type` video): `fetch` (Stage Media Range, clip only) stages the window's picture through the owning connector's read route; `embed` asks the Models Service for TwelveLabs Marengo Embed 3.0 visual, audio and transcription clip vectors in one asynchronous Bedrock invocation; `wait` parks the run on a task token; `store` writes the vectors into the tenant's video vector index as the window's slice, so a re-announced window replaces exactly its own vectors and nothing else.

Each vector carries its own time range on the asset's timeline, so a hit is a moment a player can seek to, on the derived asset covering the window when the source's connector cuts derived assets, else on the source asset.

Needs Bedrock model access for Marengo Embed 3.0 and the `indexes` capability (the video vector index the store step writes into). Installs alone, or as part of the `live-source-analysis` package beside the transcript pipeline.
