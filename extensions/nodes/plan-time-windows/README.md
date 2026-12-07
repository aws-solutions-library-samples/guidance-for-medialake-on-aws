# Plan Time Windows

Splits a long timeline into bounded windows and emits them as 'items', the list the Map Items node fans out over. Use it wherever a stage cannot process a whole asset in one invocation: a Lambda wall is 900 s and this deployment's ASR runs at a real-time factor of 1.121, so one invocation fits about 803 s of audio. Modality-agnostic — it plans a timeline, not audio — so the same node serves transcription, VAD, video analysis or any series that has to be processed in parts.

## Inputs

- `input` — any. Carries the regions or the duration to plan over.

## Outputs

- `items` — any. items: [{index, start, end, extent_sec, regions?}] plus window_count and oversized_windows. 'items' is the name Map Items reads by default, so the two compose with no configuration between them.

Runs as `lambda`.
