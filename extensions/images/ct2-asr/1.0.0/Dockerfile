# =============================================================================
# ct2-asr — CTranslate2 Whisper speech recognition (faster-whisper)
# =============================================================================
# A second ASR decoder beside onnx-asr, with the same request and response, so a pipeline
# selects between them with transcribe-window's `model` alone. See src/handler.py for the
# measurement that motivated it.
#
# NO base_image: the only shared base is onnx-runtime-base, and nothing here uses its
# onnxruntime pin, its thread sizing or the node middleware — CTranslate2 sizes its own
# pool from the cpu_threads the handler passes. faster-whisper does pull onnxruntime in
# (for its Silero VAD, which this image never enables), at the version m2cv6 runs.
#
# Contains NO MODEL: the CTranslate2 directory is read from the package bundle (staged at
# install, manifest verified against MEDIALAKE_BUNDLE_DIGEST) and fetched to /tmp on cold start. Baking
# weights in would mean an image rebuild per re-pin, and one image serves every
# CTranslate2 Whisper the registry points at it.
#
# The build context is the REPO ROOT, so COPY paths are repo-root-relative.

# REPRODUCIBLE: pinned by digest.
FROM public.ecr.aws/lambda/python:3.13@sha256:8ea751d7978fa550d12dc170f765b0a9c444cf0c6d51e6b6a98595b7fb9a93be

# One CTranslate2 pool, sized by the handler; OpenMP must not build a second one off the
# HOST core count, which on a fractional-vCPU function is slower than one thread.
ENV OMP_NUM_THREADS=1 \
    OMP_WAIT_POLICY=PASSIVE

COPY extensions/images/ct2-asr/1.0.0/requirements.lock /tmp/requirements.lock
# Hash-verified.
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
    && rm -rf /root/.cache/pip

COPY extensions/images/ct2-asr/1.0.0/src/batching.py ${LAMBDA_TASK_ROOT}/batching.py
COPY extensions/images/ct2-asr/1.0.0/src/ct2_assets.py ${LAMBDA_TASK_ROOT}/ct2_assets.py
COPY layers/model-serving/python/model_bundle.py ${LAMBDA_TASK_ROOT}/model_bundle.py
COPY extensions/images/ct2-asr/1.0.0/src/handler.py ${LAMBDA_TASK_ROOT}/handler.py

# Fail the BUILD, not the first cold start, if the native wheels installed but cannot load
# (wrong architecture, missing shared library) or the handler cannot import.
RUN python -c "import ctranslate2, faster_whisper, av, numpy, handler; \
    print('ctranslate2', ctranslate2.__version__, 'faster-whisper', faster_whisper.__version__); \
    assert 'int8' in ctranslate2.get_supported_compute_types('cpu')"

CMD ["handler.handler"]
