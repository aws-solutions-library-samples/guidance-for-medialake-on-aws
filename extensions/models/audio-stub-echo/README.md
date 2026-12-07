# Audio stub (SageMaker async)

Echo stub for the audio.model-request.v1 contract on a CPU SageMaker async endpoint; proves wiring, quotas and the result path without a model.

Runs on the trusted `sagemaker-async` driver, served by the `audio-stub-serving` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
