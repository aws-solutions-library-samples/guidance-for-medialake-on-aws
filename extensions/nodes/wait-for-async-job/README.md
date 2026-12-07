# Wait for Async Job

Pauses the pipeline (Step Functions .waitForTaskToken) until an external async job (e.g. a MediaConvert transcode) completes, then resumes downstream nodes with the completion result. Registers the job's task token in the pending-jobs table; the async-completion router resumes the execution on the completion event.
