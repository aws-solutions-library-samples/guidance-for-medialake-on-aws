# =============================================================================
# onnx-asr — Whisper ONNX speech recognition
# =============================================================================
# Derives from onnx-runtime-base and adds only handler code. It contains NO MODEL:
# the six pinned artifacts (two ONNX graphs, four JSON) are read from the package
# bundle the lambda-container driver names (its manifest verified against
# MEDIALAKE_BUNDLE_DIGEST) and fetched to /tmp on cold start — the same discipline as onnx-inference, for the same reason. Baking
# weights in would mean an image build per model re-pin.
#
# NO ffmpeg, NO librosa, NO torch, NO transformers — and each of those absences is
# a decision rather than an omission:
#
#   * ffmpeg: Whisper wants 16 kHz mono, and `audio-normalize` already emits exactly
#     that as its `asr_derivative`, transcoded from the LOCAL master so the source
#     decodes once for the whole pipeline. Resampling here would duplicate a decode
#     path that is already built, licence-reviewed and tested, run it once per region
#     instead of once per asset, and re-open the aliasing question a non-integer
#     44100:16000 ratio raises. The runner reads PCM WAV with the standard library's
#     `wave` module instead, so it needs no audio dependency at all.
#   * librosa: the log-mel front end is ~60 lines of numpy against parameters read
#     from the pinned `preprocessor_config.json`. Pulling in librosa (and with it
#     numba, llvmlite and soundfile) to avoid those lines would add far more cold
#     start than it saves, on a function whose memory is also its CPU entitlement.
#   * transformers/torch: only the tokenizer's DECODE direction is needed (ids to
#     text), which is a vocabulary lookup plus the byte-level unicode inverse. The
#     BPE merge machinery is encode-only and never runs here.
#
# ARG BASE_IMAGE must be declared BEFORE the FROM that uses it — Docker's own rule.
# Declared after, it substitutes an empty string and the error names neither the ARG
# nor the manifest. The buildspec passes a DIGEST-pinned reference resolved from the
# base image it built earlier in the same run.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Handler code only. onnxruntime, numpy, the OpenMP/intra-op thread sizing and the
# node middleware all come from the base; re-installing any of them here would let
# the two drift, which is the whole failure the base exists to prevent.
COPY extensions/images/onnx-asr/1.0.0/src/asr_assets.py ${LAMBDA_TASK_ROOT}/asr_assets.py
COPY extensions/images/onnx-asr/1.0.0/src/audio_io.py ${LAMBDA_TASK_ROOT}/audio_io.py
COPY extensions/images/onnx-asr/1.0.0/src/mel.py ${LAMBDA_TASK_ROOT}/mel.py
COPY extensions/images/onnx-asr/1.0.0/src/tokens.py ${LAMBDA_TASK_ROOT}/tokens.py
COPY extensions/images/onnx-asr/1.0.0/src/segments.py ${LAMBDA_TASK_ROOT}/segments.py
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/onnx-asr/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

CMD ["handler.handler"]
