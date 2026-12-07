# =============================================================================
# onnx-text-inference — sentence segmentation (SaT) for the m2c-v6 port
# =============================================================================
# Derives from onnx-runtime-base and adds the HF tokenizers library plus handler code.
# It contains NO MODEL: the three pinned artifacts (the graph, config.json and
# tokenizer.json) are read from the package bundle (manifest verified against
# MEDIALAKE_BUNDLE_DIGEST) and fetched to /tmp on cold start — the same discipline as
# onnx-inference, onnx-asr and onnx-audio-inference.
#
# WHY THIS IS NOT onnx-audio-inference
# ------------------------------------
# SaT is a TEXT model. Its graph takes input_ids + attention_mask and answers
# logits[batch, sequence, 1] — a per-token sentence-boundary probability. Nothing about
# it reads audio, and putting a 250,002-entry XLM-R subword tokenizer inside a container
# whose stated contract is "reads a 16 kHz mono WAV" would make that contract a lie for
# the sake of one fewer image. The two share the ONNX runtime, and the base already
# provides that.
#
# OPERATIONAL NOTE — /tmp
# -----------------------
# The graph is ~427 MB (an fp16 export of a 3-layer XLM-R whose 250k-token embedding
# table dominates). Lambda's default /tmp is 512 MB, which leaves ~85 MB of headroom, so
# the function MUST be published with raised ephemeral storage. This is recorded on the
# registry entry too; it is the one deployment constraint that does not surface until a
# cold start in a real account.
#
# ARG BASE_IMAGE must be declared BEFORE the FROM that uses it — Docker's own rule.
# Declared after, it substitutes an empty string and the error names neither the ARG nor
# the manifest. The buildspec passes a DIGEST-pinned reference resolved from the base
# image it built earlier in the same run.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# tokenizers only. onnxruntime, numpy, the OpenMP/intra-op thread discipline and the node
# middleware all come from the base; re-installing any of them here would let the two
# drift, which is the whole failure the base exists to prevent.
COPY extensions/images/onnx-text-inference/1.0.0/requirements.lock /tmp/requirements.lock
# Hash-verified; resolved against onnx-runtime-base 1.2.0's lock.
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
    && rm -rf /root/.cache/pip /tmp/requirements.lock

COPY extensions/images/onnx-text-inference/1.0.0/src/assets.py ${LAMBDA_TASK_ROOT}/assets.py
COPY extensions/images/onnx-text-inference/1.0.0/src/chunking.py ${LAMBDA_TASK_ROOT}/chunking.py
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/onnx-text-inference/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

# Fail the BUILD if the native tokenizers wheel installed but cannot load — the most
# likely way this image breaks (wrong architecture, missing shared library) and silent
# until the first cold start. Also pins the sequence limit that shapes the windowing:
# it was MEASURED against the export (512 runs, 513 raises a position-embedding Gather
# out-of-bounds), so a re-pin that changes it should fail here.
RUN python -c "\
import tokenizers, chunking;\
print('tokenizers', tokenizers.__version__);\
assert chunking.MAX_SEQUENCE_TOKENS == 512;\
assert chunking.plan_token_windows(662)[-1].end == 662;\
assert len(chunking.plan_token_windows(512)) == 1"

CMD ["handler.handler"]
