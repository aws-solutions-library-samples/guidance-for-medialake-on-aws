# All-In-One Music Structure Analyzer serving container.
#
# Emits song structure: sections with labels, BPM, beats and downbeats. SageMaker Async,
# x86 GPU, same reasons as demucs-serving: serverless is CPU-only, capped at 6 GB
# and roughly 60 s of processing; SageMaker has no arm64 GPU inference family.
#
# Whether structure BELONGS on GPU async is B4's open question and is deliberately not
# settled here — this model's own compute is far smaller than Demucs', so the serverless
# envelope may well fit a single song. The registry carries the instance choice, so
# answering that question is a registry change plus a re-measure, not an image change.
#
# WHY NOT THE AWS PYTORCH DLC — MEASURED, NOT ASSUMED
#
# demucs-serving builds FROM the DLC, and the first version of this image did too. It does
# not work, and the reason is worth recording because nothing about it is visible until an
# import runs:
#
#   ImportError: .../natten/libnatten...so: undefined symbol:
#   _ZN3c106detail23torchInternalAssertFailEPKcS2_jS2_RKSs
#
# The `RKSs` in that mangled name is `const std::string&` in the PRE-C++11 ABI. NATTEN's
# prebuilt wheels are compiled against the official PyTorch wheels, which are built with
# `_GLIBCXX_USE_CXX11_ABI=0`; the DLC compiles PyTorch itself with the cxx11 ABI, so the
# symbol NATTEN's extension needs is simply not in the DLC's libtorch. No version pin
# fixes that — it is an ABI mismatch, not a version mismatch. The options were to compile
# NATTEN from source against the DLC's torch (nvcc, tens of minutes, on every build) or to
# take torch from the same place NATTEN was built against. This does the latter.
#
# So the base is a plain Python image and torch comes from PyTorch's own index. That is
# not a downgrade: nothing here used the DLC's SageMaker toolkit, because serve.py
# implements the /ping + /invocations contract directly, exactly as demucs-serving does.
# It also removes a cross-account ECR pull from the build.
#
# GPU WITHOUT A CUDA BASE IMAGE
#
# The `+cu118` wheel brings its CUDA runtime as ordinary pip dependencies —
# `nvidia-cublas-cu11`, `nvidia-cudnn-cu11`, `nvidia-nccl-cu11`, `triton` and the rest,
# confirmed in the build log — so the only thing needed from the host is the NVIDIA driver,
# which every SageMaker GPU instance provides. A `nvidia/cuda` base would add a duplicated
# toolkit and a Docker Hub pull to the build for nothing.
#
# (A local `pip --dry-run` reported NO nvidia packages here, and that reading was wrong:
# `--platform` does not set `platform_system` for marker evaluation, so on a macOS host
# every `platform_system == "Linux"` dependency evaluates away. The same artefact makes
# allin1's Darwin-only `natten` marker look required. Cross-platform dry-runs are good for
# checking that an index can satisfy a pin; they are not evidence about which
# platform-gated dependencies will be installed.)
#
# WHY torch 2.2 SPECIFICALLY
#
# allin1 1.1.0 imports `natten1dqkrpb` / `natten1dav` / `natten2dqkrpb` / `natten2dav`
# from `natten.functional` at module import of its DiNAT backbone. Those are the PRE-0.17
# NATTEN API; 0.15.1 is the last release that exposes them, its prebuilt wheels stop at
# torch 2.2, and 0.17's — which would reach 2.4 — no longer have those names. The chain
# closes on 2.2.
# REPRODUCIBLE: the base is pinned by digest (the tag is a label),
# OS packages are fixed versions from a dated Debian snapshot with no OS upgrade, and
# every Python package installs from a hash-verified lock.
FROM public.ecr.aws/docker/library/python:3.10-slim-bookworm@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370

# ffmpeg for decode, libsndfile for soundfile, libgomp for torch's CPU paths, and the
# compiler for madmom's Cython extension. git is no longer needed: madmom comes from a
# hash-pinned GitHub archive, not a git clone.
RUN rm -f /etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261101T000000Z bookworm main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261101T000000Z bookworm-updates main' \
        'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261101T000000Z bookworm-security main' \
        > /etc/apt/sources.list \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ffmpeg=7:5.1.9-0+deb12u1 \
        build-essential=12.9 \
        libsndfile1=1.2.0-1+deb12u1 \
        libgomp1=12.2.0-14+deb12u1 \
    && rm -rf /var/lib/apt/lists/*

COPY extensions/images/allin1-serving/1.0.0/pip.lock /tmp/pip.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/pip.lock && rm /tmp/pip.lock

# torch 2.2.0+cu118 (NATTEN's ABI, see above), NATTEN, allin1 and boto3 from
# requirements.lock; madmom from its hash-checked archive, without the non-commercial model
# submodule. The script checks the result imports and that torch was not moved.
COPY extensions/images/allin1-serving/1.0.0/build.lock /tmp/build.lock
COPY extensions/images/allin1-serving/1.0.0/requirements.lock /tmp/requirements.lock
COPY extensions/images/allin1-serving/1.0.0/install-allin1.sh /tmp/install-allin1.sh
COPY extensions/images/allin1-serving/1.0.0/src/madmom_models_init.py /tmp/madmom_models_init.py
RUN chmod +x /tmp/install-allin1.sh \
    && ALLIN1_VERSION=1.1.0 \
       MADMOM_COMMIT=27f032e8947204902c675e5e341a3faf5dc86dae \
       MADMOM_SHA256=9ed8d684642891cb51b78231ee6226143f5d45aee5dcfc3ba7cfeb7c97ab8900 \
       /tmp/install-allin1.sh \
    && rm -f /tmp/install-allin1.sh /tmp/madmom_models_init.py /tmp/build.lock /tmp/requirements.lock

COPY extensions/images/allin1-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# HF_HUB_OFFLINE is a BACKSTOP, not the mechanism. serve.py replaces allin1's model loader
# so the eight pinned checkpoints are read from the staged model mount; this makes any code
# path that still tries to reach HuggingFace fail loudly instead of silently downloading
# weights the registry never reviewed. Same reasoning as demucs-serving's TORCH_HOME.
#
# HF_HOME points at /tmp rather than at the model mount: huggingface_hub creates its cache
# directory eagerly, and /opt/ml/model is read-only, so aiming it there would turn a
# backstop into an import-time crash. Offline mode is what forbids the download; the cache
# location only decides where a permitted one would land.
ENV HF_HUB_OFFLINE=1 \
    HF_HOME=/tmp/hf \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1

# allin1 defaults its byproduct directories to CWD-relative ./demix and ./spec. Named
# explicitly under /tmp because the container filesystem is read-only apart from it, and
# because the demix directory is exactly where the reused stems have to land.
ENV ALLIN1_DEMIX_DIR=/tmp/allin1/demix \
    ALLIN1_SPEC_DIR=/tmp/allin1/spec

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
