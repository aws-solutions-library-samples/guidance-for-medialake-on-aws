# WeSpeaker ResNet34-LM (ONNX)

Speaker embeddings for clustering diarization turns, WeSpeaker VoxCeleb ResNet34-LM, ONNX on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `onnx-audio-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
