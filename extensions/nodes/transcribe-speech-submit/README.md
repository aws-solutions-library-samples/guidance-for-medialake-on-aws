# Submit Speech Transcription

Queues an asynchronous SPEECH transcription and returns a job handle for Wait For Async Job to park on. This is Media2Cloud V6's 'Run whisper, align, sentence splitting models' state, and it is the transcribe half of the diarization chain: Submit Speech Transcription, then Wait For Async Job, then Collect Speech Transcription. It exists as its own node rather than borrowing the lyrics pair because the two callers want opposite treatment of the spans they pass. A music detector emits milliseconds and its spans are already the size it chose, so widening them would transcribe speech either side of a song. The speech segmenter emits SECONDS and its spans are turn boundaries, a diarization answer that can be a fraction of a second long and is not decodable as it stands. Serving both from one node meant inferring the caller from the region shape at runtime and gating the widening on that guess, which is one silent flip away from either mistake. So this node takes seconds only, states the contract instead of detecting it, and owns the decode-window planning: regions closer than the merge gap become one contiguous window, and a window still under the floor is padded up to it. Neither operation can drop audio, since a window is only ever the same size or larger. Clamping, cue merging and summarising all need the result, so they belong to Collect Speech Transcription — putting the region arithmetic in both halves is exactly what makes a double-applied offset invisible in the output.

## Inputs

- `audio` — audio, s3_uri, any. Output of Diarize Segment, carrying speech_regions in seconds, plus Audio Normalize's 16 kHz mono asr_derivative and the asset id.

## Outputs

- `job_handle` — async_job_handle. Flat job_id and event_source for Wait For Async Job, plus the language, translate flag, decode windows and duration that Collect Speech Transcription needs on the far side of the wait.
- `failure` — error. Emitted when the transcription could not be submitted.

Runs as `lambda`.
