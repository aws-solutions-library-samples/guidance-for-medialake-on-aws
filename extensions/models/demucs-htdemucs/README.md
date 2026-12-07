# Demucs HTDemucs

Hybrid Transformer Demucs four-stem music source separation (vocals, drums, bass, other) on a scale-to-zero GPU SageMaker async endpoint.

Runs on the trusted `sagemaker-async` driver, served by the `demucs-serving` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
