# =============================================================================
# onnx-inference — ONE image serving EVERY model
# =============================================================================
# Derives from onnx-runtime-base, adds only a handler. It contains NO MODEL: the
# graph's pin comes from the package bundle (manifest verified against
# MEDIALAKE_BUNDLE_DIGEST), its calling convention from the package's spec.embedding
# (MEDIALAKE_MODEL_CONTRACT), and the model itself is downloaded to /tmp on cold start.
#
# That is what makes "adding a model is one package" true. Baking a model in here would mean an image build per model, which is the
# property the single shared image exists to avoid.
#
# ARG BASE_IMAGE must be declared BEFORE the FROM that uses it — Docker's own rule.
# Declared after, it substitutes an empty string and the resulting error names
# neither the ARG nor the manifest. The buildspec passes a DIGEST-pinned reference
# resolved from the base image it built earlier in the same run.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# The handler only. onnxruntime, numpy, the thread sizing and the node middleware
# all come from the base — re-installing any of them here would defeat the point of
# having a base and would let the two drift.
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/onnx-inference/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py
COPY extensions/images/onnx-inference/1.0.0/src/preprocess.py ${LAMBDA_TASK_ROOT}/preprocess.py

CMD ["handler.handler"]
