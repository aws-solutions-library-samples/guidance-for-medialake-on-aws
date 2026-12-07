# ONNX Inference

The inference handler. One image serving every model — the artifact location, digest and calling convention arrive as env vars from SSM, and the model is downloaded to /tmp on cold start. Frames arrive as S3 references and are decoded and preprocessed here under the function's own role. Built after its base_image: image_registry.py orders bases first, and the build resolves each base to the digest it just pushed.
