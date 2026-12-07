# Submit Word Alignment

Submits a transcript and the audio it was transcribed from to wav2vec2 CTC forced alignment, handing a job handle to a Wait For Async Job step. Pair it with Align Words. This is the step m2cv6 performs between transcription and sentence splitting — its speech-diarization workflow runs one operation named 'Run whisper, align, sentence splitting models' per chunk. Alignment is what turns an ASR transcript's SEGMENT bounds into WORD timings, and word timings are the only thing carrying both characters and time, which is what SaT's character offsets have to be mapped back onto. Nothing here decodes: the transcript is an input and the answer is where each of its words sits.

## Inputs

- `transcript` — any. The transcription step's output, carrying the text to place in time.

## Outputs

- `output` — any. event_source and job_id flat at the top, plus the digest of the submitted transcript and the audio URI it was aligned against.

Runs as `lambda`.
