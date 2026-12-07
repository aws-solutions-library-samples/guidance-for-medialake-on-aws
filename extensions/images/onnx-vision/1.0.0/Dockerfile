# =============================================================================
# onnx-vision: image classification and object detection
# =============================================================================
# Derives from onnx-runtime-base and adds only the handler, like onnx-inference. It holds
# no model: the graph, config.json and preprocessor_config.json come from the package
# bundle (verified against MEDIALAKE_BUNDLE_DIGEST), the task and tensor names from the
# package's spec.vision (MEDIALAKE_MODEL_CONTRACT). Nothing from the repository runs.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/onnx-vision/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py
COPY extensions/images/onnx-vision/1.0.0/src/vision.py ${LAMBDA_TASK_ROOT}/vision.py
CMD ["handler.handler"]
