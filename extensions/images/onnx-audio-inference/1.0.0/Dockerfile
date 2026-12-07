# =============================================================================
# onnx-audio-inference — audio ONNX serving (m2c-v6 native diarization)
# =============================================================================
# The audio counterpart to onnx-inference. Derives from onnx-runtime-base and adds
# only handler code. It contains NO MODEL: the pinned artifacts are read from the
# package bundle (manifest verified against MEDIALAKE_BUNDLE_DIGEST) and fetched to
# /tmp on cold start — the same discipline as onnx-inference and onnx-asr, for the
# same reason. Baking weights in would mean an image build per model re-pin.
#
# WHY THIS IS NOT onnx-inference
# ------------------------------
# onnx-inference is generic over models because every model it serves takes the same
# tensor from the same media type: a JPEG decoded to a normalised square. Its
# preprocess.py is Pillow + ImageNet normalisation, calibrated against the shot
# thresholds in medialake_node_core.shots. It has no WAV reader at all, so pointing an
# audio model at it produces a function that cannot read its own input.
#
# This image is generic on the same terms one level out: it reads a 16 kHz mono WAV and
# applies the front end the model's own digest-verified preprocessor_config.json
# declares. Two are implemented — PyAnnoteFeatureExtractor (raw waveform) and
# WeSpeakerFeatureExtractor (kaldi fbank + utterance CMN) — and a model declaring
# anything else is refused by name rather than served the nearest available front end.
#
# NO ffmpeg, NO librosa, NO torch, NO transformers — each absence a decision:
#
#   * ffmpeg: both models want 16 kHz mono, and `audio-normalize` already emits exactly
#     that as its `asr_derivative`, transcoded from the LOCAL master so the source
#     decodes once for the whole pipeline. Resampling here would duplicate a decode
#     path that is already built and licence-reviewed, run it once per chunk instead of
#     once per asset, and re-open the aliasing question a non-integer 44100:16000 ratio
#     raises. The runner reads PCM WAV with the standard library's `wave` module.
#   * librosa / torchaudio: the fbank front end is ~120 lines of numpy against
#     parameters read from the pinned preprocessor_config.json, and it is verified
#     against a committed torchaudio-generated fixture to 7.5e-05. Pulling in torch
#     (and numba, llvmlite, soundfile) to avoid those lines would add far more cold
#     start than it saves, on a function whose memory is also its CPU entitlement.
#
# ARG BASE_IMAGE must be declared BEFORE the FROM that uses it — Docker's own rule.
# Declared after, it substitutes an empty string and the error names neither the ARG
# nor the manifest. The buildspec passes a DIGEST-pinned reference resolved from the
# base image it built earlier in the same run.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Handler code only. onnxruntime, numpy, the OpenMP/intra-op thread sizing and the node
# middleware all come from the base; re-installing any of them here would let the two
# drift, which is the whole failure the base exists to prevent.
COPY extensions/images/onnx-audio-inference/1.0.0/src/assets.py ${LAMBDA_TASK_ROOT}/assets.py
COPY extensions/images/onnx-audio-inference/1.0.0/src/audio_io.py ${LAMBDA_TASK_ROOT}/audio_io.py
COPY extensions/images/onnx-audio-inference/1.0.0/src/align.py ${LAMBDA_TASK_ROOT}/align.py
COPY extensions/images/onnx-audio-inference/1.0.0/src/fbank.py ${LAMBDA_TASK_ROOT}/fbank.py
COPY extensions/images/onnx-audio-inference/1.0.0/src/frames.py ${LAMBDA_TASK_ROOT}/frames.py
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/onnx-audio-inference/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

# Fail the BUILD if the pure-numpy front end disagrees with the committed torchaudio
# reference, rather than discovering it as subtly wrong voiceprints in a deployed
# account. This is the file whose errors are invisible in the output (see fbank.py's
# docstring), so it is the one worth a build gate.
COPY extensions/images/onnx-audio-inference/1.0.0/tests/fixtures ${LAMBDA_TASK_ROOT}/_fixtures
RUN python -c "\
import numpy as np, wave, fbank, frames;\
h=wave.open('${LAMBDA_TASK_ROOT}/_fixtures/voice_1s_16k_mono.wav','rb');\
s=np.frombuffer(h.readframes(h.getnframes()), dtype='<i2').astype(np.float32)/32768.0;\
ref=np.load('${LAMBDA_TASK_ROOT}/_fixtures/wespeaker_reference.npz');\
d=np.abs(fbank.compute_fbank(s, apply_cmn=False)-ref['fbank']).max();\
print('fbank max abs diff vs torchaudio:', d);\
assert d < 1e-3, f'fbank front end diverges from the reference by {d}';\
assert frames.FRAME_DURATION_SEC == 270/16000;\
assert frames.frames_for_samples(160000) == 589" \
    && rm -rf ${LAMBDA_TASK_ROOT}/_fixtures

CMD ["handler.handler"]
