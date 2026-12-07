# Audio Stub Serving

Echo container for the audio-intelligence SageMaker path. Implements the SageMaker /ping + /invocations interface against the audio.model-request.v1 contract: reads the request JSON, writes result.json to the request's output.resultPrefix, returns an acknowledgement. Proves alias → internal-sagemaker → async job → ModelJobCompleted → wait-for-async-job wiring and the account's SageMaker quotas before any real model lands. NOT a Lambda image — it is pulled by a SageMaker endpoint execution role. arm64: it runs on a Graviton async endpoint.


## audio-stub-serving-x86 (linux/amd64)

The same echo container built for x86_64, sharing one source tree with audio-stub-serving (the stub is stdlib + boto3, so nothing in it is architecture-specific). It exists to exercise the amd64 build path and SageMaker SERVERLESS inference, which is x86-only — so a serverless endpoint is only definable against an amd64 image. A distinct image_id rather than a second platform on one id because one id maps to one ECR tag and one SSM parameter set; two platforms under one id would overwrite each other.
