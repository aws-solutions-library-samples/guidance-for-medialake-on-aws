# All-In-One music structure

Song structure analysis (sections, labels, BPM, beats and downbeats) with All-In-One on a scale-to-zero GPU SageMaker async endpoint.

Runs on the trusted `sagemaker-async` driver, served by the `allin1-serving` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
