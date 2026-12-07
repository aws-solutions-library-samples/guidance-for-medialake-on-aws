# SaT 3-layer sentence segmentation (ONNX)

Segment any Text (sat-3l-sm) sentence boundaries for transcripts, ONNX on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `onnx-text-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
