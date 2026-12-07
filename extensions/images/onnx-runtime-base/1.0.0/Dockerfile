# =============================================================================
# onnx-runtime-base — a SHARED BASE IMAGE, not a Lambda
# =============================================================================
# Contains ONNX Runtime, numpy, deterministic thread sizing, and the shared node
# middleware on the task-root import path. It contains NO MODEL and NO HANDLER.
#
# Why a base image rather than putting this in each node's Dockerfile:
# every consumer would otherwise re-resolve the same native dependency, and a fix
# to the thread sizing (the expensive, easy-to-get-wrong part) would have to be
# copied into each one. Here a fix is a version bump, and the buildspec's
# --extra-path on this directory forces every dependent image to rebuild — without
# that, a base fix silently does not propagate.
#
# Built by layers/build_config/buildspec-pipeline-node-images.yml BEFORE node
# images, derived from extensions/images/<id>/<version>/image-manifest.json, and pushed as
# `onnx-runtime-base-{version}`. Consumers declare
# `base_image: "onnx-runtime-base@1.1.0"` in their node manifest; the buildspec
# resolves that to a digest-pinned reference and passes it as --build-arg BASE_IMAGE.
#
# The build context is the REPO ROOT (set by the buildspec), so COPY paths below
# are repo-root-relative.

# REPRODUCIBLE: pinned by digest; the tag is a readable label.
FROM public.ecr.aws/lambda/python:3.13@sha256:8ea751d7978fa550d12dc170f765b0a9c444cf0c6d51e6b6a98595b7fb9a93be

# -----------------------------------------------------------------------------
# 1. OpenMP thread discipline — set BEFORE onnxruntime is ever imported.
# -----------------------------------------------------------------------------
# These must be image-level env, not something ort_init sets, because the OpenMP
# runtime reads them at library load — which happens during the first
# `import onnxruntime`, before any of our code could run.
#
# OMP_NUM_THREADS=1: ONNX Runtime manages its own intra-op pool (sized at runtime
#   from the function's memory allocation — see src/ort_init.py). Leaving OpenMP to
#   ALSO detect cores gives two independent pools sized off the HOST's core count,
#   which on a fractional-vCPU function is slower than single-threaded.
# OMP_WAIT_POLICY=PASSIVE: the default is ACTIVE, which spins while waiting for
#   work. Spinning on a function with less than a full vCPU competes with the very
#   work it is waiting for.
ENV OMP_NUM_THREADS=1 \
    OMP_WAIT_POLICY=PASSIVE \
    KMP_BLOCKTIME=0

# -----------------------------------------------------------------------------
# 2. ONNX Runtime + numpy.
# -----------------------------------------------------------------------------
# Pinned exactly, not floored. An ONNX Runtime minor bump can change kernel
# selection and therefore change embedding values in the last decimals — and those
# values are compared against committed reference vectors by tolerance (as
# revised). An unpinned runtime turns that acceptance test into a coin flip that
# fails on an unrelated rebuild.
COPY extensions/images/onnx-runtime-base/1.0.0/requirements.lock /tmp/requirements.lock
# Every wheel is verified against its SHA-256 in the lock.
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock \
    && rm -rf /root/.cache/pip

# -----------------------------------------------------------------------------
# 3. Shared node middleware (Python).
# -----------------------------------------------------------------------------
# Container Lambdas cannot attach layers, so the middleware is baked in on the
# task-root import path — the same two trees every container node COPYs. Both are
# hashed by the buildspec's --extra-path arguments; a COPY here without a matching
# --extra-path there produces an image that is stale by construction.
COPY layers/node-middleware-python/python/node_middleware ${LAMBDA_TASK_ROOT}/node_middleware
COPY layers/node-middleware-python/python/medialake_node_core ${LAMBDA_TASK_ROOT}/medialake_node_core

# -----------------------------------------------------------------------------
# 4. The session bootstrap.
# -----------------------------------------------------------------------------
COPY extensions/images/onnx-runtime-base/1.0.0/src/ort_init.py ${LAMBDA_TASK_ROOT}/ort_init.py

# Fail the BUILD if onnxruntime cannot actually load, rather than discovering it on
# a cold start in a deployed account. A native wheel that installed but does not
# import (wrong architecture, missing shared library) is the most likely way this
# image breaks, and it is silent until first invocation.
RUN python -c "import onnxruntime, numpy, ort_init; \
    from PIL import Image, features; \
    print('onnxruntime', onnxruntime.__version__, 'numpy', numpy.__version__, 'pillow', Image.__version__); \
    assert 'CPUExecutionProvider' in onnxruntime.get_available_providers(); \
    assert features.check('jpg'), 'Pillow has no JPEG decoder — every frame read would fail at runtime'; \
    assert hasattr(Image, 'LANCZOS'), 'the calibrated letterbox resamples with LANCZOS'; \
    assert ort_init.intra_op_threads(4096) == 2"

# Deliberately NO CMD. This image is a base: a consumer sets its own handler. A CMD
# here would make an incompletely-configured consumer image look runnable.
