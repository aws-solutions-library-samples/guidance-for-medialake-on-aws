# Whisper small (ONNX)

Whisper small speech recognition, ONNX on CPU in Lambda; multilingual transcripts with segment timestamps.

Runs on the trusted `lambda-container` driver, served by the `onnx-asr` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
