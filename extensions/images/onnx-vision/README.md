# ONNX Vision

The serving image of the `onnx-vision-lambda` profile: image classification and object detection on Lambda for ONNX models imported from
the Hugging Face Hub. It derives from `onnx-runtime-base` and adds a handler that reads the
graph, `config.json` (labels) and `preprocessor_config.json` (resize, rescale, normalize)
from the verified bundle. Called by the Models Service's `POST /models/vision` route.
