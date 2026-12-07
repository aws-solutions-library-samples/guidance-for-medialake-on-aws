# Live Source Analysis

What a live source's windows become while the source is still live. One run per window the assets service announces (`MediaWindowReady`): `live-source-transcript-pipeline` stages the window's audio, transcribes it with Amazon Transcribe and publishes the cues as the window's slice of `audio.transcript`; `live-source-vectors-pipeline`, for windows with a picture, stages the clip, embeds it with TwelveLabs Marengo and stores the clip vectors as the window's slice of the asset's vectors. Both write onto the asset the window belongs to: the derived asset whose range covers it when the source's connector cuts derived assets, else the source asset.

Nothing in the package names a connector, store or integration. Set `transcribe_language` at import (default `en-US`). Needs Bedrock model access for Marengo Embed 3.0 and the `indexes` capability.
