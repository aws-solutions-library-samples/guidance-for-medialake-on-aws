# Whisper large-v3-turbo (ONNX)

Whisper large-v3-turbo speech recognition, ONNX on CPU in Lambda; higher accuracy than small at more memory.

Runs on the trusted `lambda-container` driver, served by the `onnx-asr` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
