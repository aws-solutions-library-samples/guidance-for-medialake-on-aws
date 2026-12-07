# DINOv2 ViT-S/14 registers (CLS)

DINOv2 ViT-S/14 with registers, CLS image embedding (384 dims), ONNX on CPU in Lambda.

Runs on the trusted `lambda-container` driver, served by the `onnx-inference` image. Every weight is
pinned by SHA-256 in `manifest.yaml`; exported weights also pin each source file.
