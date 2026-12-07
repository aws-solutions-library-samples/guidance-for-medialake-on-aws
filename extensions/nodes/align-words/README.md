# Align Words

Collects a finished wav2vec2 forced-alignment job and emits the timed WORD LIST the sentence splitter consumes. Pair it with Submit Word Alignment across a Wait For Async Job step. Emits words as {word, start, end} in seconds — the shape Submit Sentence Split reads — alongside the transcript it aligned, so the pair downstream can rebuild the same string the splitter's character offsets index. Refuses if the transcript it holds no longer matches the one that was submitted, because word timings mapped onto different words would give every sentence a slightly wrong time and carry the wrong audio into its voiceprint.

## Inputs

- `completion_result` — async_job_result, any. Output of the upstream Wait For Async Job node. Supplies the alignment job id and, from the job handle's metadata, the digest of the transcript that was submitted.

## Outputs

- `words` — any. output.words is [{word, start, end}] in seconds — point Submit Sentence Split's 'words' config at it (a whole-value reference), since across a Wait For Async Job step the resume payload carries only the job handle. Also carries output.word_count, output.audio_uri, output.audio_duration_sec and output.job_id.
- `failure` — error. Emitted when no job id can be resolved, the job did not succeed, the job returned no words list, a word row has no usable start/end, or nothing aligned while failOnEmpty is on.

Runs as `lambda`.
