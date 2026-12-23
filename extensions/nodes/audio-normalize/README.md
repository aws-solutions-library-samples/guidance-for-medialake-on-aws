# Audio Normalize (canonical WAV)

Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate and channel layout — for timing-sensitive audio intelligence (music detection, source separation, structure analysis). MP3 and other lossy decoders introduce 20-40 ms timing offsets that beat/downbeat tracking cannot tolerate; every audio-intelligence model reads this WAV, never the source container. Optionally also emits a 16 kHz mono derivative for speech/lyrics models. The source is read by streaming through a loopback range proxy (never staged on ephemeral disk); outputs are written to the managed Derived bucket with tenant-scoped keys and emitted as ready-to-register managed components for representation-register. Sources with no audio stream skip gracefully (proxy: null contract), so the node is safe in mixed audio+video pipelines.

## Runtime

Runs on AWS Lambda (HEAVY profile, 600-second timeout; about 25 GiB of source at the measured read
rate). Use it for steps that usually find the WAV already made, such as the 16 kHz speech copy: an
in-line reuse returns without a decode, so a Fargate task start would cost more than the work. To
decode whole originals of any length, use
[Audio Normalize (canonical WAV, Fargate)](../audio-normalize-fargate/README.md). That node has no
handler of its own: its image runs this node's `src/`, so the two produce the same analysis WAV
and a change here ships in both.
