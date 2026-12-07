# Submit Speaker Segmentation

Submits one audio chunk to pyannote segmentation-3.0 and hands a job handle to a Wait For Async Job step. Pair it with Diarize Segments, which reads the finished job and emits speech and overlap regions. Async by necessity rather than because the model is slow: a node reaches the Models Service through API Gateway, whose 29-second timeout is a hard limit, and a request carries a cold start plus a model download plus inference over a chunk whose size the pipeline chooses — Media2Cloud V6's own fixed chunk is 720 seconds. Serving it inline would make the legal chunk size a function of a gateway timeout.

## Inputs

- `audio` — any. One chunk of the asset's ASR audio derivative.

## Outputs

- `output` — any. event_source and job_id flat at the top of the payload, which is the shape Wait For Async Job reads.

Runs as `lambda`.
