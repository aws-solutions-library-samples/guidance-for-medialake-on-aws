# Collect Speech Transcription

Reads a finished speech transcription job and emits the transcript that Align Words and Split Sentences consume. The collect half of the diarization transcribe chain, after Submit Speech Transcription and Wait For Async Job. Two things it does that the lyrics collect node does not, both of which were parity gaps while the diarization pipeline borrowed that node. First, it carries language_confidence through, and reports it as unknown rather than as 0.0 when the model does not say — Media2Cloud V6 reports 0.9999 and the native document reported 0.0 purely because nothing filled the field in, which states as fact that the language is almost certainly wrong. Full parity on the value additionally needs language detection, which the pinned ONNX ASR image does not implement. Second, it merges cues separated by less than the merge gap threshold, which is V6's asr_cfg.merge_gap_threshold_sec of 0.2: Whisper opens a new cue at any pause it notices, including the breath inside a single clause, and those fragments otherwise reach the sentence splitter as separate rows. It deliberately does NOT rebase by a region offset. The lyrics path needs that because it can transcribe a cropped vocal stem whose own timeline starts at zero; this path always transcribes the whole ASR derivative with regions, and the ASR crops per region and returns cues in asset time already, so an offset here would be applied twice.

## Inputs

- `completion_result` — async_job_handle, any. Output of Wait For Async Job, carrying the job handle for the submitted transcription.

## Outputs

- `transcript` — transcript, any. Cues in asset time with the detected language and its confidence, ready for Align Words. Also carries counts of what was clamped, dropped and merged.
- `failure` — error. Emitted when the job failed or its result could not be read.

Runs as `lambda`.
