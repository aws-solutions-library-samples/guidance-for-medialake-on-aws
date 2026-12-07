# Audio stub (Lambda)

The echo stub on the Lambda runtime (`lambda-runtime-v1`), for the `lambda-container`
driver. It replaces the SageMaker Serverless stub (`audio-stub-serving-x86` on
`sagemaker-serverless`), which is not used because SageMaker Serverless has no VPC
configuration.

It runs the same `audio.model-request.v1` echo as `audio-stub-serving`: the invocation
event is the contract JSON, the result is written to `{output.resultPrefix}/result.json`,
and the response is the acknowledgement. The echo logic is `audio-stub-serving`'s
`serve.py`, copied in at build time so the two stubs cannot drift.
