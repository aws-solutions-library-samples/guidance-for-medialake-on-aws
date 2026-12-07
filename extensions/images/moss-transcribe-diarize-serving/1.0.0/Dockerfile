# MOSS-Transcribe-Diarize 0.9B serving container — self-hosted speech models, phase 1.
#
# SageMaker Async, x86 GPU (ml.g5.xlarge, A10G 24 GB). Not Graviton and not serverless, and
# all three are forced rather than chosen (the same chain as demucs-serving):
#
#   * The model is a 0.9B transformer that must run on CUDA for a long window to finish
#     inside SageMaker's 3600 s processing cap; CPU would take tens of minutes per window.
#   * The GPU has to be x86: SageMaker offers no arm64 GPU inference family (`ml.g5g` is
#     EC2-only) and aarch64 CUDA wheels ship no kernels for it.
#   * A long-form transcription is minutes of wall clock, which no synchronous or
#     serverless (~60 s) path survives.
#
# WEIGHTS AND REMOTE CODE ARE NOT BAKED IN
#
# The model bundle (bf16 safetensors, tokenizer, and the three remote-code .py files) is
# staged separately (scripts/model_runtime/stage_bundle.py, the runtime build path) into the model-data prefix and read at
# container start from `SM_MODEL_DIR` (SageMaker mounts the model data there). Same reason
# as demucs-serving: a one-line wrapper fix would otherwise re-push ~1.8 GB through a GPU
# image build, and every artefact's digest is reviewed in the registry rather than buried
# in a layer. serve.py verifies the SHA-256 of the three remote-code files and config.json
# against the reviewed pins at startup and fails closed on a mismatch.
#
# OFFLINE
#
# `trust_remote_code=True` executes code from the mount, so the container must never reach
# the network for weights or code. HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE force that, and
# HF_HOME points at the read-only model mount as a backstop so any path that still tries to
# download fails on a read-only filesystem instead of succeeding.
#
# BASE IMAGE
#
# AWS's PyTorch inference DLC (torch 2.6.0 / CUDA 12.4 / py312). The DLC already carries a
# CUDA/cuDNN/PyTorch combination AWS supports on this instance family and ships the
# SageMaker inference toolkit.
#
# REPRODUCIBLE: the base is pinned by DIGEST; the tag is kept only as
# a readable label. It is the DLC's newest 2.6.0 GPU build, `...-sagemaker-v1.84` (pushed
# 2026-06-15), the digest 1.0.1 already recorded in BASE_IMAGE_DIGEST. No apt step runs:
# 1.0.1's OS upgrade made the image depend on the day of the build, and its one OS package,
# libsndfile, is not needed because the locked soundfile 0.14.0 manylinux wheel bundles
# `libsndfile_x86_64.so`. OS fixes now arrive by moving this digest to a newer DLC build in
# a new image version.
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312-cu124-ubuntu22.04-sagemaker@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

# transformers 5.x + the MOSS package + soundfile, installed from a fully hash-pinned lock
# with `--require-hashes --no-deps`, so nothing unlisted (in particular no generic torch
# wheel) can be pulled in. See the header of install-moss.sh. The MOSS commit is pinned; `transformers==5.6.0` is the lowest
# version satisfying the MOSS pyproject floor (>=5.6.0,<6) and its core needs only torch>=2.4
# — torch>=2.8 is MOSS' OPTIONAL `torch-runtime` extra, which is deliberately NOT installed,
# so the DLC's torch 2.6 is kept.
COPY extensions/images/moss-transcribe-diarize-serving/1.0.0/install-moss.sh /tmp/install-moss.sh
COPY extensions/images/moss-transcribe-diarize-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN chmod +x /tmp/install-moss.sh \
    && TRANSFORMERS_VERSION=5.6.0 \
       MOSS_COMMIT=e3bdd93f8ad58418e04659818efd5fd87a0bc486 \
       /tmp/install-moss.sh \
    && rm -f /tmp/install-moss.sh /tmp/requirements.lock

COPY extensions/images/moss-transcribe-diarize-serving/1.0.0/src/moss_core.py /opt/program/moss_core.py
COPY extensions/images/moss-transcribe-diarize-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# Recorded into the document's provenance by serve.py. IMAGE_VERSION is the image id/version
# pair; BASE_IMAGE_DIGEST is the base DLC digest the manifest pins (a build input, not
# this image's own digest, which provenance reports as null unless the deployment injects
# CONTAINER_DIGEST).
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HOME=/opt/ml/model \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/program \
    OMP_NUM_THREADS=1 \
    IMAGE_VERSION=moss-transcribe-diarize-serving/1.0.0 \
    BASE_IMAGE_DIGEST=sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
