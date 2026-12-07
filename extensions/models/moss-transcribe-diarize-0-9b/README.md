# MOSS-Transcribe-Diarize 0.9B

MOSS-Transcribe-Diarize 0.9B (`OpenMOSS-Team/MOSS-Transcribe-Diarize`, Apache-2.0) as a runtime-installable model package: it transcribes and diarizes one window of audio in a single autoregressive pass and answers the Models Service `transcribe` capability with the canonical `speech-transcript.v1` document. It runs on the trusted `sagemaker-async` driver as a scale-to-zero `ml.g5.xlarge` (A10G) endpoint, served by the `moss-transcribe-diarize-serving` image (`sagemaker-serving-v1` contract, amd64). Every weight and the three Hub remote-code files are pinned to revision `704aa4a9` by SHA-256; the serving container verifies the remote code against those reviewed hashes at startup, so `trust_remote_code` executes only reviewed code.

## When to use

English speech where speaker turns matter (interviews, meetings, TV episodes) and a self-hosted, in-account model is required. Assets up to six hours are accepted; anything longer than 30 minutes is windowed at 30 minutes per pass, because a single long pass was measured to end generation early.

## Gotchas

- GPU only, and amd64 only: SageMaker offers no arm64 GPU inference family, and a multi-minute window needs CUDA to finish inside the 3600-second invocation ceiling.
- Segment timestamps only; word timestamps are `null`.
- Scoring is English only, although the model supports 50+ languages.
