# Diarize Segments

Reads a finished speaker-segmentation job and emits two timelines: speech and overlap. Pair it with Submit Speaker Segmentation across a Wait For Async Job step. Emits NO speaker identity, deliberately: pyannote runs as a sliding window (10 s at 1 s steps, per Media2Cloud V6's own config) and its local speaker indices are scoped to one window, so labels derived across windows merge different people — silently, since the output stays well formed. What survives a window boundary is the NUMBER of concurrent speakers, which is a function of the powerset class alone, so that is what this reports. Global identity comes later from voiceprint clustering over whole sentences. Overlap regions are not subtracted from speech regions: the embedding step takes a sentence's speech and removes the overlapped parts, so it needs both. Applies Media2Cloud V6's runtime vad_cfg durations.

## Inputs

- `job` — any. The resumed Wait For Async Job payload carrying the job handle.

## Outputs

- `output` — any. speech_regions and overlap_regions in seconds on the asset timeline, plus the model's own frame duration and frame count. No speaker identity.

Runs as `lambda`.
