# MOSS Transcription & Diarization (Evaluation)

The evaluation variant of `moss-transcription-diarization-pipeline`. It runs the same
windowed MOSS-Transcribe-Diarize transcription, seam de-duplication and speaker linking, and
writes the `speech-transcript.v1` document (from the stitch / link nodes) and the
diarization JSON + WebVTT under the execution prefix, but registers no representations and
writes no asset metadata. Use it with a run group over a test corpus; score the documents
outside the platform.
