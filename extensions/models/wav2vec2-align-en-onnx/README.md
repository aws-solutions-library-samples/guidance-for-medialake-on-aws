# wav2vec2 English aligner (ONNX)

Forced alignment of an existing English transcript to word timings with a wav2vec2 CTC model, int8 ONNX exported in the staging build.

Runs on the trusted `lambda-container` driver, served by the `onnx-audio-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
