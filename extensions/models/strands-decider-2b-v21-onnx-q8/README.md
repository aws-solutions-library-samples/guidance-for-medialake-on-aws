# Strands decider 2B v21 (ONNX q8)

Strands decider 2B (hobson v21) vision-language decisions, q8 ONNX exported in the staging build, on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `decider-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
