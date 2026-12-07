# Demucs v4 (htdemucs) source-separation serving container.
#
# SageMaker Async, x86 GPU. Not Graviton and not serverless, and both are forced rather
# than chosen:
#
#   * Serverless is CPU-only, capped at 6 GB and roughly 60 s of processing. Demucs on a
#     full track exceeds all three.
#   * Separation on CPU for long-form content exceeds the async one-hour processing cap,
#     so GPU is a requirement.
#   * The GPU has to be x86: SageMaker offers no arm64 GPU inference family (`ml.g5g` is
#     EC2-only), and aarch64 CUDA wheels carry no Turing kernels — so a Graviton build
#     could not run on `ml.g4dn` even if the family existed.
#
# WEIGHTS ARE NOT BAKED IN
#
# The checkpoint is staged separately by AudioModelArtifactBuild into
# `models/audio/demucs-htdemucs/{version}/` and read at container start from
# `SM_MODEL_DIR` (SageMaker mounts the model data there). Two reasons: a one-line fix to
# the wrapper would otherwise re-push hundreds of megabytes through a GPU image build,
# and the digest of every weight file is reviewed in the registry rather than buried in a
# layer.
#
# serve.py assembles a Demucs LocalRepo from that mount at startup and passes `--repo`, so
# the checkpoint is resolved from disk and the network is never consulted. `TORCH_HOME` is
# NOT what achieves that — demucs 4.1.0 consults the HuggingFace hub before any local
# cache — it is set to the read-only model mount purely as a backstop, so that any code
# path which still tries to download weights fails on a read-only filesystem instead of
# succeeding. A container that can silently fetch its own weights is a container whose pin
# means nothing.
#
# BASE IMAGE
#
# AWS's PyTorch inference DLC rather than nvidia/cuda + pip install torch: the DLC already
# carries a CUDA/cuDNN/PyTorch combination AWS supports on this instance family, which is
# the part that is genuinely hard to get right, and it ships the SageMaker inference
# toolkit. Pinned by tag AND digest at build time via the manifest's base_image handling.
# REPRODUCIBLE: the same DLC digest moss-transcribe-diarize-serving
# 1.0.2 pins; the tag is a readable label.
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312-cu124-ubuntu22.04-sagemaker@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

# ffmpeg for decode/encode of the stems. torchaudio ships with the DLC but relies on an
# ffmpeg being present for several formats, and the analysis master is WAV in / stems WAV
# out, so this is not optional.
# ffmpeg at a fixed version from a dated Ubuntu snapshot, with no OS upgrade: the
# package set no longer depends on the day of the build. OS fixes arrive by moving the
# DLC digest and this snapshot date in a new image version.
RUN rm -f /etc/apt/sources.list.d/* \
    && printf '%s\n' \
        'deb [check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261101T000000Z jammy main universe' \
        'deb [check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261101T000000Z jammy-updates main universe' \
        'deb [check-valid-until=no] https://snapshot.ubuntu.com/ubuntu/20261101T000000Z jammy-security main universe' \
        > /etc/apt/sources.list \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ffmpeg=7:4.4.2-0ubuntu0.22.04.1 \
    && rm -rf /var/lib/apt/lists/*

# demucs 4.1.0 from PyPI — the maintained successor to the archived
# facebookresearch/demucs (homepage github.com/adefossez/demucs), MIT licensed, which is
# what puts it inside ALLOWED_LICENSES. Pinned exactly: `demucs>=4` would let a future
# release change the stem set or the checkpoint format under a reviewed digest.
#
# The install is HASH-LOCKED (requirements.lock, --require-hashes --no-deps) and it lives
# in a script rather than inline here because the torch check needs a heredoc and this
# image is built by a plain `docker build` with no BuildKit syntax directive, where `RUN`
# heredocs do not parse.
COPY extensions/images/demucs-serving/1.0.0/install-demucs.sh /tmp/install-demucs.sh
COPY extensions/images/demucs-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN chmod +x /tmp/install-demucs.sh \
    && DEMUCS_VERSION=4.1.0 /tmp/install-demucs.sh \
    && rm -f /tmp/install-demucs.sh /tmp/requirements.lock

COPY extensions/images/demucs-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# The DLC's entrypoint expects a model server; this container serves the contract
# directly, the same shape as the phase-0 stub, so the interface is one thing across
# every audio model.
#
# TORCH_HOME is a backstop only (see the header): serve.py passes `--repo` so demucs never
# resolves a model over the network. Pointing it at the read-only model mount means any
# path that still tries to cache a download fails loudly.
ENV TORCH_HOME=/opt/ml/model \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
