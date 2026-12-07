# =============================================================================
# decider-inference — Strands Decider (Qwen3.5-2B-Base + v21 LoRA + pointer head) on ONNX
# =============================================================================
# Derives from onnx-runtime-base (ONNX Runtime 1.26, numpy, Pillow, ort_init thread rule)
# and adds the HF tokenizers library plus the runtime port. It contains NO MODEL: the
# bundle (decoder, embeddings, vision encoder, head, config, tokenizer — ~3.8 GB) arrives as
# one environment variable of pinned S3 locations and digests and is fetched to /tmp on
# cold start, the same discipline as onnx-inference, onnx-asr and ct2-asr.
#
# WHY A SEPARATE IMAGE
# --------------------
# The Decider is neither an embedder (onnx-inference: image -> vector) nor a text model
# answering logits per token (onnx-text-inference). It runs THREE graphs — a vision
# encoder, an embedding table and a cache-I/O decoder — plus a numpy pointer head, with a
# prompt grammar and an image-token splice that are the upstream engine's contract. That
# runtime is what this image is.
#
# OPERATIONAL NOTE — memory and /tmp
# ----------------------------------
# Peak RSS is ~6 GB (three sessions + a 4-image request) and the bundle is ~3.8 GB on
# /tmp, so the function MUST be published at 10,240 MB memory and 10,240 MB ephemeral
# storage. Both are on the registry entry. Cold start: ~40 s download + ~5 s sessions.
#
# ARG BASE_IMAGE must be declared BEFORE the FROM that uses it — Docker's own rule.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

COPY extensions/images/decider-inference/1.0.0/requirements.lock /tmp/requirements.lock
# Hash-verified; resolved against onnx-runtime-base 1.2.0's lock.
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
    && rm -rf /root/.cache/pip /tmp/requirements.lock

COPY extensions/images/decider-inference/1.0.0/src/assets.py ${LAMBDA_TASK_ROOT}/assets.py
COPY extensions/images/decider-inference/1.0.0/src/decider_runtime.py ${LAMBDA_TASK_ROOT}/decider_runtime.py
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/decider-inference/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

# Fail the BUILD if the native tokenizers wheel cannot load, and pin the two geometry
# facts the image splice depends on: a 448-px-long-side 16:9 frame (448x252 -> smart_resize
# 448x256) yields a 16x28 patch grid = 112 merged tokens, and a square 448 yields 196.
RUN python -c "\
import tokenizers, decider_runtime as rt, numpy as np;\
print('tokenizers', tokenizers.__version__);\
assert rt.smart_resize(252, 448) == (256, 448);\
assert rt.image_tokens_for_grid(np.array([[1, 16, 28]])) == [112];\
assert rt.image_tokens_for_grid(np.array([[1, 28, 28]])) == [196];\
assert rt.derive_confidence([0.25, 0.25, 0.25, 0.25]) == 0.0 and rt.derive_confidence([1.0, 0.0]) == 1.0"

CMD ["handler.handler"]
