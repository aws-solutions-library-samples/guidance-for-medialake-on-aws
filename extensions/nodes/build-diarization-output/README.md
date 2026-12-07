# Build Transcription & Diarization Output

Builds the rich JSON transcript and its WebVTT playback projection from aligned words, sentences, and speaker labels. It writes the execution artifacts and the pointer block, and can also copy both text products into deterministic, content-addressed managed locations and returning registration-ready descriptors.

The JSON keeps full words, sentences, speakers, timing, and confidence. WebVTT carries interoperable cues with voice spans; rich transcript data is not duplicated into VTT metadata.

## Inputs

- `labels` — Cluster Speakers output. Sentence text/times and aligned words may arrive through configured references.

## Outputs

- `output` — legacy execution pointers and speaker-turn segments, plus managed `caption` and `transcript` descriptors when publication is enabled.

Runs as `lambda`.
