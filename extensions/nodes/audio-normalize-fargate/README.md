# Audio Normalize (canonical WAV, Fargate)

Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate and channel layout — for timing-sensitive audio intelligence (music detection, source separation, structure analysis). MP3 and other lossy decoders introduce 20-40 ms timing offsets that beat/downbeat tracking cannot tolerate; every audio-intelligence model reads this WAV, never the source container. Optionally also emits a 16 kHz mono derivative for speech/lyrics models. The source is read by streaming through a loopback range proxy (never staged on ephemeral disk); outputs are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Sources with no audio stream skip gracefully (proxy: null contract), so the node is safe in mixed audio+video pipelines.

## Runtime

Runs on ECS Fargate, so a whole original of any length can be decoded: the state's
`timeout_seconds` (default 4 hours) is the only wall clock, and `heartbeat_seconds` bounds a task
that never starts. The Analysis Audio Pipeline uses it. It runs the handler of
[Audio Normalize (canonical WAV)](../audio-normalize/README.md), the Lambda node, so both produce
the same analysis WAV; use that one for steps that usually reuse an existing WAV.

## Source

This node holds no handler of its own. Its image copies `audio-normalize/1.0.0/src/` (the handler
and its `requirements.txt`), so a fix to that handler ships in both nodes. The image build hashes
that folder too, so a change there rebuilds this image. Lint gate G28 refuses a second copy of the
handler in this folder.
