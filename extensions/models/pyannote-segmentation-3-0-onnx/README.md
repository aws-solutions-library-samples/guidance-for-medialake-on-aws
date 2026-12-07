# pyannote segmentation 3.0 (ONNX)

Speaker segmentation (who speaks when, frame level) for native diarization, ONNX on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `onnx-audio-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
