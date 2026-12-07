# Hugging Face diffusers serving container for the diffusers-async profile.
#
# SageMaker Async on x86 GPU (`ml.g6e.xlarge` by default, an L40S with 48 GB): diffusion
# models need CUDA, and SageMaker has no arm64 GPU inference family.
#
# WEIGHTS ARE NOT BAKED IN. The build stages the selected repository files, each checked
# against its SHA-256 in the generated package, into the model bundle; SageMaker mounts it
# at /opt/ml/model, and serve.py verifies it against MEDIALAKE_BUNDLE_DIGEST before
# loading anything. One image serves every allowlisted model, so importing a model never
# builds an image.
#
# NOTHING FROM THE REPOSITORY RUNS. The Hub is offline for the whole process
# (HF_HUB_OFFLINE), the pipeline class comes from an allowlist in serve.py, and the model
# directory may hold no Python files. See serve.py's header.
#
# BASE IMAGE: AWS's PyTorch inference DLC, pinned by digest, the same one demucs-serving
# and moss-transcribe-diarize-serving use: torch 2.6.0, CUDA 12.4, Python 3.12.
FROM 763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.6.0-gpu-py312-cu124-ubuntu22.04-sagemaker@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172

COPY extensions/images/hf-diffusers-serving/1.0.0/install-diffusers.sh /tmp/install-diffusers.sh
COPY extensions/images/hf-diffusers-serving/1.0.0/requirements.lock /tmp/requirements.lock
RUN chmod +x /tmp/install-diffusers.sh \
    && DIFFUSERS_VERSION=0.42.1 /tmp/install-diffusers.sh \
    && rm -f /tmp/install-diffusers.sh /tmp/requirements.lock

COPY extensions/images/hf-diffusers-serving/1.0.0/src/serve.py /opt/program/serve.py
COPY layers/model-serving/python/model_bundle.py /opt/program/model_bundle.py

# Set here too, so nothing that runs before serve.py's own settings can reach the Hub.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_DATASETS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/tmp/hf-home \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1

EXPOSE 8080
ENTRYPOINT ["python", "/opt/program/serve.py"]
