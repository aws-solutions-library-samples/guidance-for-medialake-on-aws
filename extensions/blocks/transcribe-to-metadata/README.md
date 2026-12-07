# Transcribe to metadata

Presign the source, transcribe it as a queued job, and write the transcript into the asset's metadata.

Made of: `presign-url → transcribe-submit → wait-for-async-job → transcribe-collect → update-asset-metadata`.

Lifted from `aws-transcribe-pipeline`. A block is authoring vocabulary: dropping it places these nodes with their connections and the values they read from each other; the Step Function compiles them exactly as if placed one at a time.

**Why it queues.** *Start Transcription* (`transcribe-submit`) asks the Models Service for an asynchronous transcription and hands back a job; *Await Transcription* parks the execution on that job until it finishes; *Read Transcript* (`transcribe-collect`, the reader whose input is `completion`) turns the finished job into segments. The Models Service refuses an inline call to Amazon Transcribe, which is asynchronous, so the inline `transcribe-audio` node cannot take this block's place.

The transcription settings (model, language, diarization) live on *Start Transcription*, and every preset sets them there. Amazon Transcribe batch needs the language named (`en-US`); it never detects one. The *Speech — auto-detect language* preset uses Wizper, which does.
