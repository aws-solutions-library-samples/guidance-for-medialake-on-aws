# Audio stub (Lambda)

Echo stub for the audio.model-request.v1 contract on the Lambda runtime; replaces the SageMaker Serverless stub.

Runs on the trusted `lambda-container` driver, served by the `audio-stub-lambda` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
