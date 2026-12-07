# Transcribe (Collect)

Reads a transcript from a speech-to-text job that has already finished, and emits it as node
outputs: the full text, OpenTimelineIO-timed cues ready for a timeline write, and an asset-whole
summary block. It never calls the provider and never polls: by the time it runs there is nothing
left to wait for.

It is the last step of an asynchronous transcription:

```
presign-url → transcribe-submit → wait-for-async-job → transcribe-collect → update-asset-metadata ×2
```

`transcribe-submit` starts the provider job (for example Amazon Transcribe), `wait-for-async-job`
parks the execution until the provider's completion event resumes it, and this node makes exactly
one read through the Models Service, which owns the provider credential and response shape. Leave
**Transcription Job ID** blank to take the job from the upstream Wait For Async Job node; set it
only to re-read a specific job.

Its outputs match [Transcribe Audio](../transcribe-audio/README.md), the node that transcribes
inline with a synchronous provider, apart from an added `job_id`. Both therefore feed the same two
`update-asset-metadata` steps (`itemsSourcePath: segments` and `sourcePath: transcript_summary`).
Like Transcribe Audio, it writes no metadata itself: pair it with one `update-asset-metadata` at
`grain=segments` and one at `grain=asset`.
