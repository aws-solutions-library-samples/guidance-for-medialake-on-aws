# Submit Sentence Split

Joins the ASR word list into one string and submits it to SaT (segment-any-text) for sentence segmentation, handing a job handle to a Wait For Async Job step. Pair it with Split Sentences. The text is built from the WORD LIST rather than from the transcriber's own transcript, because the collect step has to map SaT's character offsets back to times and words are the only thing carrying both characters and timing — a transcript's punctuation, casing and spacing differ, so its offsets would refer to a string that cannot be reconstructed from words. Records the SHA-256 of exactly what it sent so the collect step can prove it rebuilt the same string.

## Inputs

- `words` — any. Timed words from transcription.

## Outputs

- `output` — any. event_source and job_id flat at the top, plus the digest of the submitted text and the path the words came from.

Runs as `lambda`.
